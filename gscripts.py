"""Apps Script projects bound to a spreadsheet – create one, push to it, pull it, find it again.

The Apps Script API creates a project bound to a file when `projects.create` names that file as
`parentId`, and reads or replaces the project's files through `getContent` and `updateContent`.
It has no lookup the other way: nothing in it finds the project bound to a given spreadsheet. So
the project's id is recorded on the spreadsheet itself, as developer metadata under RECORD_KEY –
a Sheets feature, which is why this serves gsheets alone. A project made by hand in the editor
stays unknown until `script-adopt` records its id, which the editor shows under Project Settings.

`updateContent` replaces the whole project: a file left out is deleted, and an edit made in the
editor since is overwritten. So the record also keeps a digest of the content last pulled or
pushed, and a push refuses when the project no longer matches it, unless forced.

The scope is opt-in (`auth.py --scripts`): a token carrying it can rewrite the code that runs
inside any spreadsheet its account can edit, and nothing else here needs that.
"""

import hashlib
import json
import os
import sys

# Imported before anything of Google's, since `gauth` hides the warnings those print on import.
from gauth import DryRun, RetryingRequest, ToolError, credentials, require_scope, send
from googleapiclient.discovery import build

SCOPE = "https://www.googleapis.com/auth/script.projects"
RECORD_KEY = "gsheets.appsScriptProject"
EDITOR_URL = "https://script.google.com/d/{}/edit"

COMMANDS = ("script", "script-pull", "script-push", "script-adopt")
NEEDED = {"script-pull": 1, "script-push": 1, "script-adopt": 1}

# The API's file types by local suffix, and back. The manifest is the one JSON file a
# project holds, always named appsscript.
TYPES = {".gs": "SERVER_JS", ".js": "SERVER_JS", ".html": "HTML"}
SUFFIXES = {"SERVER_JS": ".gs", "HTML": ".html", "JSON": ".json"}
MANIFEST = "appsscript"


def api():
    """The `projects` collection of the Apps Script API, already retrying."""
    require_scope(SCOPE, "Apps Script", how="--scripts")
    return build("script", "v1", credentials=credentials(),
                 requestBuilder=RetryingRequest).projects()


def file_name(f):
    """A project file's name on disk: Code -> Code.gs, appsscript -> appsscript.json."""
    return f["name"] + SUFFIXES.get(f["type"], "")


def digest(files):
    """One fingerprint of a project's content, whatever order its files come in.

    Only name, type and source count – getContent adds function sets and timestamps,
    which change without anyone editing the code.
    """
    h = hashlib.sha256()
    for f in sorted(files, key=lambda f: f["name"]):
        h.update(json.dumps([f["name"], f["type"], f.get("source", "")]).encode("utf-8"))
    return h.hexdigest()[:16]


def read_dir(path):
    """The project files a directory holds, as the API spells them.

    Anything else in it is refused rather than skipped: a push replaces the whole project,
    so what it sends must be exactly what the directory shows.
    """
    files, other = scan(path)
    if other:
        raise ToolError(f"{path} holds {', '.join(other)}, which no Apps Script project takes – "
                        f"only .gs, .js, .html and {MANIFEST}.json. Move the rest out, since a push "
                        f"replaces the project with exactly what the directory holds")
    return files


def scan(path):
    """A directory's project files, and the names of everything else in it but dotfiles."""
    if not os.path.isdir(path):
        raise ToolError(f"{path} is not a directory")
    files, other, seen = [], [], {}
    for root, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for n in sorted(names):
            if n.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(root, n), path).replace(os.sep, "/")
            stem, ext = os.path.splitext(rel)
            kind = "JSON" if rel == MANIFEST + ".json" else TYPES.get(ext)
            if kind is None:
                other.append(rel)
                continue
            if stem in seen:
                raise ToolError(f"{seen[stem]} and {rel} are the same project file {stem!r} – "
                                f"keep one")
            seen[stem] = rel
            try:
                with open(os.path.join(root, n), encoding="utf-8") as fh:
                    files.append({"name": stem, "type": kind, "source": fh.read()})
            except UnicodeDecodeError:
                raise ToolError(f"{rel} is not UTF-8 text, which is all a project file "
                                f"can hold") from None
    return files, other


def local_path(path, f):
    """Where a project file goes on disk – never outside `path`, whatever its name says."""
    parts = file_name(f).split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ToolError(f"the project file {f['name']!r} has a name that is no path inside "
                        f"{path} – not writing it")
    return os.path.join(path, *parts)


def read_record(sheet):
    """The spreadsheet's properties and its recorded project: (properties, metadataId, record).

    The properties carry the title and time zone a new project takes. metadataId and record
    are None where nothing is recorded yet.
    """
    meta = sheet.service.get(spreadsheetId=sheet.id, fields=(
        "properties(title,timeZone),developerMetadata(metadataId,metadataKey,metadataValue)"
    )).execute()
    props = meta.get("properties", {})
    for m in meta.get("developerMetadata", []):
        if m.get("metadataKey") != RECORD_KEY:
            continue
        try:
            record = json.loads(m.get("metadataValue") or "")
        except ValueError:
            record = None
        if not isinstance(record, dict) or not record.get("scriptId"):
            raise ToolError(f"the spreadsheet's {RECORD_KEY!r} metadata is not a record this "
                            f"tool wrote – `script-adopt <script-id>` replaces it")
        return props, m["metadataId"], record
    return props, None, None


def write_record(sheet, meta_id, record):
    """Create the record, or replace the value of the one there – one batchUpdate."""
    value = json.dumps(record, sort_keys=True)
    if meta_id is None:
        request = {"createDeveloperMetadata": {"developerMetadata": {
            "metadataKey": RECORD_KEY, "metadataValue": value,
            "location": {"spreadsheet": True}, "visibility": "DOCUMENT"}}}
    else:
        request = {"updateDeveloperMetadata": {
            "dataFilters": [{"developerMetadataLookup": {"metadataId": meta_id}}],
            "developerMetadata": {"metadataValue": value}, "fields": "metadataValue"}}
    reply = send(sheet.service.batchUpdate(spreadsheetId=sheet.id,
                                           body={"requests": [request]}), sheet.dry)
    if meta_id is None:
        made = ((reply.get("replies") or [{}])[0].get("createDeveloperMetadata") or {})
        # Without the new id the next write would create a second record, so read it back.
        return (made.get("developerMetadata", {}).get("metadataId")
                or read_record(sheet)[1])
    return meta_id


def recorded(sheet):
    """The record, refusing where there is none – every command but a first push needs one."""
    props, meta_id, record = read_record(sheet)
    if record is None:
        raise ToolError("no Apps Script project is recorded on this spreadsheet – `script-push` "
                        "creates one, and `script-adopt <script-id>` records one made in the "
                        "editor (Project Settings shows its id)")
    return props, meta_id, record


def bound_here(sheet, projects, script_id):
    """Refuse a recorded project bound to another file.

    The record is the spreadsheet's own metadata, so a copy of the spreadsheet may carry
    the original's – and a push from the copy would then rewrite the original's code. The
    copy has a project of its own, copied along under a new id that only its editor shows.
    """
    parent = projects.get(scriptId=script_id).execute().get("parentId")
    if parent != sheet.id:
        raise ToolError(f"the recorded project {script_id} is bound to "
                        f"{parent or 'no file'}, not to this spreadsheet – a copy's record, most "
                        f"likely, pointing at the original's project. This spreadsheet's own "
                        f"project shows its id under Project Settings in its editor: "
                        f"`script-adopt --force` that id")


def content(projects, script_id):
    """The project's files as the API holds them now."""
    return projects.getContent(scriptId=script_id).execute().get("files", [])


def show(sheet, projects):
    """The recorded project's id and files, or None where none is recorded."""
    _, _, record = read_record(sheet)
    if record is None:
        return None
    bound_here(sheet, projects, record["scriptId"])
    return record["scriptId"], content(projects, record["scriptId"])


def pull(sheet, projects, path, force=False):
    """Write the project's files into `path`, and record what was pulled.

    Returns (files written, script files already in `path` that the project lacks). Those
    are left alone – a push would add them – rather than deleted. A file in `path` that
    differs from the project's is not overwritten unless forced: it may be work not pushed.
    """
    if os.path.exists(path) and not os.path.isdir(path):
        raise ToolError(f"{path} is a file, not a directory")
    _, meta_id, record = recorded(sheet)
    bound_here(sheet, projects, record["scriptId"])
    files = content(projects, record["scriptId"])
    targets = [(f, local_path(path, f)) for f in files]
    present = {f["name"]: f for f in (scan(path)[0] if os.path.isdir(path) else [])}
    extra = sorted(file_name(f) for name, f in present.items()
                   if name not in {g["name"] for g in files})
    differ = [file_name(f) for f in files if f["name"] in present
              and (present[f["name"]]["type"], present[f["name"]]["source"])
              != (f["type"], f.get("source", ""))]
    if differ and not force:
        raise ToolError(f"{', '.join(differ)} in {path} differ from the project's – work not "
                        f"pushed, perhaps. Pull into another directory and merge, or pass --force "
                        f"to overwrite them")
    fingerprint = digest(files)
    if sheet.dry:
        print(f"would write {', '.join(file_name(f) for f in files)} into {path}")
        if record.get("digest") != fingerprint:
            write_record(sheet, meta_id, dict(record, digest=fingerprint))
        raise DryRun()
    for f, dest in targets:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(f.get("source", ""))
    if record.get("digest") != fingerprint:
        write_record(sheet, meta_id, dict(record, digest=fingerprint))
    return [file_name(f) for f in files], extra


def in_zone(manifest, zone):
    """A new project's manifest, set to its spreadsheet's time zone.

    Google gives a new bound project America/New_York whatever its spreadsheet runs on
    (measured 2026-12-10), so a date a trigger writes would land hours off.
    """
    try:
        data = json.loads(manifest)
    except ValueError:
        return manifest
    if not zone or not isinstance(data, dict):
        return manifest
    data["timeZone"] = zone
    return json.dumps(data, indent=2)


def push(sheet, projects, path, force=False):
    """Replace the project's files with the directory's, creating the project on first push.

    Returns (scriptId, created, added, changed, removed), file names in each list.
    """
    local = read_dir(path)
    props, meta_id, record = read_record(sheet)
    created = record is None
    if created:
        if sheet.dry:
            print(f"would create a project bound to this spreadsheet, then push "
                  f"{', '.join(file_name(f) for f in local)}")
        try:
            made = send(projects.create(body={"title": props.get("title") or "Untitled",
                                              "parentId": sheet.id}), sheet.dry)
        except ToolError as err:
            if "may have landed" not in str(err):
                raise
            # Read back it cannot be: nothing finds a bound project from its spreadsheet,
            # and pushing again would bind a second one beside it, its triggers firing too.
            raise ToolError("the request creating the project went out, but no answer came "
                            "back, so a project may now be bound without being recorded. Open "
                            "Extensions > Apps Script in the spreadsheet: if a project is there, "
                            "`script-adopt` the id its Project Settings show rather than pushing "
                            "again, which would bind a second one") from err
        script_id = made["scriptId"]
        # Recorded before anything else is sent: nothing finds a bound project from its
        # spreadsheet, so one whose first push failed after this would be lost for good –
        # and should the recording itself fail, this run is the last to know the id.
        try:
            remote = content(projects, script_id)
            record = {"scriptId": script_id, "digest": digest(remote)}
            meta_id = write_record(sheet, meta_id, record)
        except Exception as err:
            raise ToolError(f"created project {script_id}, bound to this spreadsheet, but could "
                            f"not record it ({err}). `script-adopt {script_id}` records it – "
                            f"pushing again would bind a second one") from err
    else:
        script_id = record["scriptId"]
        bound_here(sheet, projects, script_id)
        remote = content(projects, script_id)
    if not any(f["type"] == "JSON" for f in local):
        manifest = [f for f in remote if f["type"] == "JSON"]
        if not manifest:
            raise ToolError(f"{path} has no {MANIFEST}.json and the project none to keep")
        kept = {k: manifest[0][k] for k in ("name", "type", "source")}
        if created:
            kept["source"] = in_zone(kept["source"], props.get("timeZone"))
        local.append(kept)

    before = {f["name"]: f for f in remote}
    names = {f["name"] for f in local}
    added = [file_name(f) for f in local if f["name"] not in before]
    changed = [file_name(f) for f in local if f["name"] in before
               and (before[f["name"]]["type"], before[f["name"]].get("source", ""))
               != (f["type"], f["source"])]
    removed = [file_name(f) for f in remote if f["name"] not in names]
    if not (added or changed or removed):
        # Already the directory's content – a push whose record write was lost, say – so
        # there is nothing to overwrite, whatever the record remembers.
        if record.get("digest") != digest(remote):
            write_record(sheet, meta_id, dict(record, digest=digest(remote)))
        return script_id, created, added, changed, removed
    if not (created or force):
        if not record.get("digest"):
            raise ToolError("this project was recorded without its content – `script-pull` "
                            "it first, so nothing made in the editor is overwritten unseen")
        if digest(remote) != record["digest"]:
            raise ToolError("the project changed since it was last pulled or pushed – an edit "
                            "in the editor, most likely. `script-pull` into another directory "
                            "and merge, or pass --force to overwrite it")
    result = send(projects.updateContent(scriptId=script_id, body={"files": local}), sheet.dry)
    write_record(sheet, meta_id, dict(record, digest=digest(result.get("files", local))))
    return script_id, created, added, changed, removed


def adopt(sheet, projects, script_id, force=False):
    """Record a project made in the editor, once it proves bound to this spreadsheet."""
    project = projects.get(scriptId=script_id).execute()
    parent = project.get("parentId")
    if parent != sheet.id:
        raise ToolError(f"project {script_id} is "
                        + (f"bound to {parent}" if parent else "standalone")
                        + " – not to this spreadsheet")
    _, meta_id, record = read_record_lenient(sheet)
    if record and record.get("scriptId") == script_id:
        return False     # recorded already – rewriting it would only drop what was pulled
    if record and record.get("scriptId") and not force:
        raise ToolError(f"this spreadsheet already records project {record['scriptId']} – "
                        f"--force replaces the record, leaving that project as it is")
    write_record(sheet, meta_id, {"scriptId": script_id})
    return True


def read_record_lenient(sheet):
    """read_record for `script-adopt`, which may replace a record it cannot parse."""
    try:
        return read_record(sheet)
    except ToolError:
        meta = sheet.service.get(spreadsheetId=sheet.id,
                                 fields="developerMetadata(metadataId,metadataKey)").execute()
        ids = [m["metadataId"] for m in meta.get("developerMetadata", [])
               if m.get("metadataKey") == RECORD_KEY]
        return {}, ids[0], {"scriptId": None}


def run_command(cmd, sheet, args, force):
    """The four commands' printing, for gsheets' dispatch – through the Client's methods."""
    if cmd == "script":
        found = sheet.script()
        if found is None:
            print("no Apps Script project is recorded on this spreadsheet – `script-push` "
                  "creates one, `script-adopt <script-id>` records one made in the editor")
            return
        script_id, files = found
        print(f"script {script_id}  {EDITOR_URL.format(script_id)}")
        for f in sorted(files, key=file_name):
            size = len(f.get("source", "").encode("utf-8"))
            print(f"  {file_name(f)}  {f['type']}  {size:,} bytes")
    elif cmd == "script-pull":
        written, extra = sheet.script_pull(args[0], force)
        print(f"pulled {len(written)} file(s) into {args[0]}: {', '.join(written)}")
        if extra:
            print(f"also in {args[0]}, not in the project – a push would add them: "
                  f"{', '.join(extra)}", file=sys.stderr)
    elif cmd == "script-push":
        script_id, created, added, changed, removed = sheet.script_push(args[0], force)
        if created:
            print(f"created Apps Script project {script_id}, bound to this spreadsheet – "
                  f"{EDITOR_URL.format(script_id)}")
        if not (added or changed or removed):
            print("nothing to push – the project already holds exactly these files")
            return
        print("pushed: " + "; ".join(f"{label} {', '.join(names)}" for label, names in
                                     (("added", added), ("changed", changed),
                                      ("removed", removed)) if names))
    elif cmd == "script-adopt":
        if not sheet.script_adopt(args[0], force):
            print(f"project {args[0]} is recorded on this spreadsheet already")
            return
        print(f"recorded Apps Script project {args[0]} on this spreadsheet – `script-pull` it "
              f"before the first push")
