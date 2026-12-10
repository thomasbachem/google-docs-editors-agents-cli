#!/usr/bin/env python3
"""Drive gdocs.py's command branches against a fake Docs API.

No network and no Google account: the token is a throwaway file, so this also
covers `create`, which would otherwise leave a document behind that no command
here deletes.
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
# Every throwaway file goes in here, removed on the way out however the run ends
SCRATCH = tempfile.mkdtemp(prefix="gapi-test-")
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)
sys.path.insert(0, os.path.join(HERE, os.pardir))
from googleapiclient.errors import HttpError  # noqa: E402

import gauth  # noqa: E402
import httplib2  # noqa: E402
import gcomments  # noqa: E402
import gdocs  # noqa: E402

calls = []
fails = []
retries = []
sent = []

# run() swaps gdocs.api for a fake, so the real one is kept to probe it
REAL_API = gdocs.api


class Exec:
    """Stands in for an HttpRequest: what --dry-run prints comes off these."""

    def __init__(self, result, body=None):
        self.result = result
        self.body = json.dumps(body) if body is not None else None
        self.uri = "https://fake/"
        self.method = "POST"

    def execute(self, **kw):
        retries.append(kw.get("num_retries"))
        sent.append(self.body)      # None for reads, so `any(sent)` means a write
        return self.result


def para(start, end, text, style="NORMAL_TEXT"):
    return {"startIndex": start, "endIndex": end,
            "paragraph": {"elements": [{"textRun": {"content": text}}],
                          "paragraphStyle": {"namedStyleType": style}}}


# One tab with a child tab; indices match the text lengths exactly.
TAB_DOC = {
    "title": "Testdoc",
    "tabs": [{
        "tabProperties": {"tabId": "t.0", "title": "Erste"},
        "documentTab": {"body": {"content": [
            {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
            para(1, 7, "Titel\n", "HEADING_1"),
            para(7, 19, "Absatz eins\n"),
        ]}},
        "childTabs": [{
            "tabProperties": {"tabId": "t.1", "title": "Kind"},
            "documentTab": {"body": {"content": [para(1, 6, "Kind\n")]}},
        }],
    }],
}

# A document from before tabs existed: content hangs off the top-level body.
LEGACY_DOC = {"title": "Alt", "body": {"content": [
    {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
    para(1, 4, "Hi\n"),
]}}

# Text inside a table must come out too, or `get` silently loses columns.
TABLE_DOC = {"title": "Mit Tabelle", "body": {"content": [
    para(1, 5, "Vor\n"),
    {"startIndex": 5, "endIndex": 17, "table": {"tableRows": [{"tableCells": [
        {"content": [para(7, 11, "A1\n")]},
        {"content": [para(11, 15, "B1\n")]},
    ]}]}},
]}}


class Docs:
    def __init__(self, doc):
        self.doc = doc

    def create(self, body=None):
        calls.append(("create", body))
        return Exec({"documentId": "FAKEDOC", "title": (body or {}).get("title")}, body=body)

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec(self.doc)

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        return Exec({"replies": [{"replaceAllText": {"occurrencesChanged": 3}}]},
                    body=kw.get("body"))


def use_token(email="tester@example.com", source="id_token", scopes=None):
    """Point the shared auth module at a throwaway token."""
    fd, path = tempfile.mkstemp(suffix=".json", dir=SCRATCH)
    with os.fdopen(fd, "w") as f:
        json.dump({"email": email, "email_source": source,
                   "scopes": scopes if scopes is not None
                   else [gauth.SHEETS_SCOPE, gauth.DOCS_SCOPE]}, f)
    gauth.TOKEN = path
    fd, spath = tempfile.mkstemp(suffix=".json", dir=SCRATCH)
    with os.fdopen(fd, "w") as f:
        json.dump({"installed": {"project_id": "test-project-42"}}, f)
    gauth.SECRETS = spath
    return path


LAST_EXIT = None


def run(argv, doc=TAB_DOC, docs=None):
    global LAST_EXIT
    LAST_EXIT = None
    calls.clear()
    retries.clear()
    sent.clear()
    gdocs.api = lambda: docs or Docs(doc)
    out, err = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            gdocs.main()
        except SystemExit as e:
            LAST_EXIT = e.code
    return out.getvalue(), err.getvalue()


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + detail) if detail else ''}")
    if not cond:
        fails.append(name)


def last_request(kind):
    return calls[-1][1]["body"]["requests"][0][kind]


print("=== gdocs.py branches (fake API) ===")
token_path = use_token()

out, _ = run(["gdocs", "whoami"])
check("whoami prints the account", out.splitlines()[0] == "tester@example.com",
      out.splitlines()[0])
check("and the project, so nothing opens the credential file to learn it",
      "project: test-project-42" in out, out.splitlines()[-1])

out, err = run(["gdocs", "create", "Mein Dokument"])
check("create prints the document URL", "document/d/FAKEDOC/edit" in out, out.splitlines()[0])
# a peer session did url=$(gdocs create …) and got the account line instead
check("create keeps stdout to the URL alone",
      out.strip() == "https://docs.google.com/document/d/FAKEDOC/edit", repr(out))
check("create names the account on stderr",
      "created in the Drive of tester@example.com" in err, repr(err))
check("create passes the title verbatim", calls[0][1] == {"title": "Mein Dokument"})

# a URL argument must reduce to the bare id
check("doc_id strips a full URL",
      gdocs.doc_id("https://docs.google.com/document/d/ABC-123_x/edit#heading=h.9") == "ABC-123_x")
check("doc_id passes a bare id through", gdocs.doc_id("ABC-123_x") == "ABC-123_x")

out, _ = run(["gdocs", "info", "ID"])
check("info prints the title", out.startswith("Testdoc"), out.splitlines()[0])
check("info prints tab ids", "tabId=t.0" in out and "tabId=t.1" in out)
check("info prints the end index", "end index=19" in out, out)
check("info outlines headings only",
      "HEADING_1" in out and "Titel" in out and "Absatz eins" not in out, out)

out, _ = run(["gdocs", "get", "ID"])
check("get prints the first tab's text", out == "Titel\nAbsatz eins\n", repr(out))

out, _ = run(["gdocs", "get", "--tab=t.1", "ID"])
check("get --tab reads a child tab", out == "Kind\n", repr(out))

out, _ = run(["gdocs", "get", "ID"], doc=LEGACY_DOC)
check("get falls back to a tab-less body", out == "Hi\n", repr(out))

out, _ = run(["gdocs", "get", "ID"], doc=TABLE_DOC)
check("get follows table cells", out == "Vor\nA1\nB1\n", repr(out))

out, err = run(["gdocs", "index", "ID"])
check("index prints start and end", "1      7" in out and "7     19" in out, out)
check("index tags the heading", "HEADING_1" in out and "sectionBreak" in out)
check("index shows newlines as escapes", "'Titel\\n'" in out, out)

# a silent cut invites comparing a preview against the full text and missing it
long_doc = {"title": "Lang", "body": {"content": [para(1, 200, "W" * 198 + "\n")]}}
out, _ = run(["gdocs", "index", "ID"], doc=long_doc)
check("index marks a truncated preview", "…'" in out, out.strip()[-30:])
check("index does not mark a short one", "…" not in run(["gdocs", "index", "ID"])[0])
check("index hints the last insert index", "insert at 18" in err, err.strip())


# --- pending suggestions: marked in get, a row each in index -------------------------
def run_(start, text, ins=None, dele=None):
    """One text run at `start`, optionally a suggested insertion or deletion."""
    tr = {"content": text}
    if ins:
        tr["suggestedInsertionIds"] = [ins]
    if dele:
        tr["suggestedDeletionIds"] = [dele]
    return {"startIndex": start, "endIndex": start + len(text), "textRun": tr}


def para_of(start, end, *elements, style="NORMAL_TEXT"):
    return {"startIndex": start, "endIndex": end,
            "paragraph": {"elements": list(elements), "paragraphStyle": {"namedStyleType": style}}}


# The shape measured on the scratch document on 2026-12-05: "darin" -> "drin" as an
# insertion and a deletion sharing one id, a suggested new paragraph, a suggested
# deletion – plus an insertion split over two styled runs and one in a table cell.
SUGGEST_DOC = {"title": "Vorschläge", "body": {"content": [
    {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
    para_of(1, 30, run_(1, "Erster Absatz mit "), run_(19, "dr", ins="s.1"),
            run_(21, "in", ins="s.1"), run_(23, "darin", dele="s.1"), run_(28, ".\n"),
            style="HEADING_1"),
    para_of(30, 44, run_(30, "Neuer Absatz.\n", ins="s.2")),
    para_of(44, 67, run_(44, "Zweiter Absatz "), run_(59, "bleibt", dele="s.3"), run_(65, ".\n")),
    {"startIndex": 67, "endIndex": 76, "table": {"tableRows": [{"tableCells": [
        {"content": [para_of(69, 73, run_(69, "A1"), run_(71, "x", ins="s.4"), run_(72, "\n"))]},
    ]}]}},
]}}

out, err = run(["gdocs", "get", "ID"], doc=SUGGEST_DOC)
check("get marks a replacement as the insertion and the deletion it proposes",
      out.startswith("Erster Absatz mit {++drin++}{--darin--}.\n"), repr(out[:60]))
check("get marks a suggested paragraph with ¶ inside the marker, the break outside",
      "\n{++Neuer Absatz.¶++}\nZweiter" in out, repr(out))
check("get marks a suggested deletion", "Zweiter Absatz {--bleibt--}.\n" in out, repr(out))
check("get marks a suggestion inside a table cell", out.endswith("A1{++x++}\n"), repr(out))
check("get counts the pending suggestions once each on stderr",
      "# 4 pending suggestion(s)" in err and "{++inserted++}" in err, repr(err))
check("get stays silent on stderr when nothing is pending",
      run(["gdocs", "get", "ID"])[1] == "")

out, _ = run(["gdocs", "index", "ID"], doc=SUGGEST_DOC)
rows = " | ".join(line.strip() for line in out.splitlines() if "suggested" in line)
check("index keeps the paragraph as the indices count it, suggestions unmarked",
      "'Erster Absatz mit drindarin.\\n'" in out and "{++" not in out, out.splitlines()[1])
check("index gives one row per suggestion piece, a styled split merged",
      "    19     23    suggested +  'drin'  s.1" in out, rows)
check("index gives the replaced text its own row under the same id",
      "    23     28    suggested -  'darin'  s.1" in out)
check("index lists a suggested paragraph and a deletion too",
      "suggested +  'Neuer Absatz.\\n'  s.2" in out and "suggested -  'bleibt'  s.3" in out)
check("index reaches a suggestion inside a table cell",
      "    71     72    suggested +  'x'  s.4" in out)

out, _ = run(["gdocs", "info", "ID"], doc=SUGGEST_DOC)
check("info's heading outline marks suggestions too", "{++drin++}{--darin--}" in out, out)

check("mark wraps each line on its own, a suggested break as ¶",
      gdocs.mark("A\nB\n", "+") == "{++A¶++}\n{++B¶++}\n", repr(gdocs.mark("A\nB\n", "+")))
check("mark shows a lone suggested break as a marked ¶",
      gdocs.mark("\n", "-") == "{--¶--}\n", repr(gdocs.mark("\n", "-")))
check("mark leaves settled text alone", gdocs.mark("a\nb", "") == "a\nb")
both = gdocs.suggestion({"textRun": {"content": "x", "suggestedInsertionIds": ["ins"],
                                     "suggestedDeletionIds": ["del"]}})
check("text one suggestion inserts and another would remove is marked removed, keeping both ids",
      both == ("-", ("del", "ins")), str(both))
shared = gdocs.suggestion({"textRun": {"content": "x", "suggestedInsertionIds": ["s"],
                                       "suggestedDeletionIds": ["s"]}})
check("an id both lists carry is given once", shared == ("-", ("s",)), str(shared))

sdoc = gdocs.Document("ID", service=Docs(SUGGEST_DOC))
check("Document.text() stays plain, as it was before suggestions were marked",
      sdoc.text().startswith("Erster Absatz mit drindarin.\n"), repr(sdoc.text()[:40]))
check("Document.text(marked=True) marks as get prints",
      sdoc.text(marked=True).startswith("Erster Absatz mit {++drin++}"),
      repr(sdoc.text(marked=True)[:40]))

# --suggest: each text-writing command proposes its change instead of making it.
SUGGESTING = {"writeMode": "SUGGEST"}
for argv in (["gdocs", "append", "--suggest", "ID", "Neu"],
             ["gdocs", "insert", "--suggest", "ID", "1", "Neu"],
             ["gdocs", "replace", "--suggest", "ID", "alt", "neu"],
             ["gdocs", "delete", "--suggest", "ID", "1", "3"],
             ["gdocs", "batch", "--suggest", "ID",
              '[{"insertText": {"location": {"index": 1}, "text": "x"}}]']):
    out, _ = run(argv)
    bodies = [kw["body"] for name, kw in calls if name == "batchUpdate"]
    check(f"{argv[1]} --suggest sends its change as a suggestion"
          + (", and says it is pending" if argv[1] != "batch" else ""),
          len(bodies) == 1 and bodies[0].get("writeControl") == SUGGESTING
          and (argv[1] == "batch" or "suggested, pending its acceptance" in out),
          f"{bodies[0].get('writeControl') if bodies else None} {out.strip()[:60]!r}")

out, _ = run(["gdocs", "append", "ID", "Neu"])
bodies = [kw["body"] for name, kw in calls if name == "batchUpdate"]
check("without --suggest a write is an edit, with no writeControl and no pending note",
      bodies and "writeControl" not in bodies[0] and "pending" not in out, out.strip())

for argv in (["gdocs", "format", "--suggest", "ID", "1", "3", '{"bold":true}'],
             ["gdocs", "style", "--suggest", "ID", "1", "3", "HEADING_1"],
             ["gdocs", "comment", "--suggest", "ID", "1", "3", "Text"],
             ["gdocs", "get", "--suggest", "ID"]):
    run(argv)
    check(f"--suggest on {argv[1]} is refused, naming where it applies, before any call",
          isinstance(LAST_EXIT, str) and "--suggest applies to" in LAST_EXIT
          and "`replace`" in LAST_EXIT and not calls, str(LAST_EXIT)[:70])

out, _ = run(["gdocs", "replace", "--suggest", "--dry-run", "ID", "alt", "neu"])
check("--dry-run shows the suggestion's writeControl in the request it would send",
      json.loads(out)["body"].get("writeControl") == SUGGESTING and not any(
          name == "batchUpdate" and "replies" in kw for name, kw in calls), out[:80])

# In-process, `suggest` covers every write the Document sends – style included.
calls.clear()
gdocs.Document("ID", service=Docs(TAB_DOC), suggest=True).style(1, 3, "HEADING_1")
check("Document(suggest=True) suggests every write it sends, a style too",
      [kw["body"].get("writeControl") for name, kw in calls if name == "batchUpdate"]
      == [SUGGESTING], str(calls[-1:]))

# A settle or a thread is no edit to propose: from a suggesting Document it still goes out plain.
calls.clear()
suggesting = gdocs.Document("ID", service=Docs({**TAB_DOC, "suggestions": [
    {"suggestionId": "s.open", "status": "OPEN"}]}), suggest=True)
suggesting.accept("s.open")
suggesting.batch([{"insertText": {"location": {"index": 1}, "text": "x"}},
                  {"acceptSuggestion": {"suggestionId": "s.open"}}])
check("a suggesting Document sends a settle plainly, and a write mixing in an edit as a suggestion",
      [kw["body"].get("writeControl") for name, kw in calls if name == "batchUpdate"]
      == [None, SUGGESTING], str([kw["body"].get("writeControl") for name, kw in calls
                                   if name == "batchUpdate"]))

# Settling: only an open suggestion, since Google rewrites a settled one's record in silence.
SETTLED_DOC = {**TAB_DOC, "suggestions": [
    {"suggestionId": "s.open", "status": "OPEN"}, {"suggestionId": "s.other", "status": "OPEN"},
    {"suggestionId": "s.done", "status": "ACCEPTED"}, {"suggestionId": "s.gone", "status": "REJECTED"}]}


def settled(argv):
    """Run a command against SETTLED_DOC: (stdout, the batchUpdate bodies, the suggestion reads)."""
    out, _ = run(argv, doc=SETTLED_DOC)
    writes = [kw["body"] for name, kw in calls if name == "batchUpdate"]
    reads = [kw for name, kw in calls if name == "get" and "suggestions(" in kw.get("fields", "")]
    return out, writes, reads


for cmd, kind, verb in (("accept", "acceptSuggestion", "accepted"),
                        ("reject", "rejectSuggestion", "rejected"),
                        ("withdraw", "deleteSuggestion", "withdrew")):
    out, writes, reads = settled(["gdocs", cmd, "ID", "s.open", "s.other"])
    check(f"{cmd} settles open suggestions in one write after one small read, and counts them",
          len(reads) == 1 and len(writes) == 1
          and writes[0]["requests"] == [{kind: {"suggestionId": "s.open"}},
                                        {kind: {"suggestionId": "s.other"}}]
          and out.strip() == f"{verb} 2 suggestion(s)", f"{out.strip()!r} {len(reads)} read(s)")

for ids, says in ((["s.open", "s.done"], "s.done is ACCEPTED"), (["s.gone"], "s.gone is REJECTED"),
                  (["s.nowhere"], "s.nowhere is not on this document")):
    _, writes, _ = settled(["gdocs", "accept", "ID", *ids])
    check(f"accepting {ids[-1]} is refused, naming what it is, and nothing is settled",
          isinstance(LAST_EXIT, str) and says in LAST_EXIT and "only an open suggestion" in LAST_EXIT
          and not writes, str(LAST_EXIT)[:80])

_, writes, _ = settled(["gdocs", "batch", "ID",
                        '[{"rejectSuggestion": {"suggestionId": "s.done"}}]'])
check("batch is held to the same check – the raw route settles nothing already settled",
      isinstance(LAST_EXIT, str) and "s.done is ACCEPTED" in LAST_EXIT and not writes,
      str(LAST_EXIT)[:70])
for argv, why in ((["gdocs", "accept", "ID", "s.open", "s.open"], "the same id given twice"),
                  (["gdocs", "batch", "ID", '[{"acceptSuggestion": {"suggestionId": "s.open"}}, '
                                            '{"rejectSuggestion": {"suggestionId": "s.open"}}]'],
                   "an accept and a reject of one id")):
    _, writes, _ = settled(argv)
    check(f"one write settling a suggestion twice – {why} – is refused, since the status is "
          f"read once before it", isinstance(LAST_EXIT, str) and "settled twice" in LAST_EXIT
          and not writes, str(LAST_EXIT)[:70])

_, writes, reads = settled(["gdocs", "batch", "ID",
                            '[{"insertText": {"location": {"index": 1}, "text": "x"}}]'])
check("a batch that settles nothing costs no suggestion read", writes and not reads,
      f"{len(reads)} read(s)")

run(["gdocs", "accept", "--tab=t.1", "ID", "s.open"], doc=SETTLED_DOC)
check("--tab is refused on accept – a suggestion's id is the whole document's",
      isinstance(LAST_EXIT, str) and "whole document's" in LAST_EXIT and not calls,
      str(LAST_EXIT)[:70])
run(["gdocs", "withdraw", "ID"], doc=SETTLED_DOC)
check("withdraw without an id is refused before any call",
      isinstance(LAST_EXIT, str) and "expected 1 argument" in LAST_EXIT and not calls,
      str(LAST_EXIT)[:70])

out, _ = run(["gdocs", "json", "ID"])
check("json round-trips the document", json.loads(out)["title"] == "Testdoc")

# append has to find the end itself, and stop one short of the final newline
out, _ = run(["gdocs", "append", "ID", "Neu"])
req = last_request("insertText")
check("append inserts at end index - 1", req["location"] == {"index": 18}, str(req["location"]))
check("append sends the text unchanged", req["text"] == "Neu")
check("append reports the range", "3 chars at [18, 21)" in out, out.strip())
check("append reads the document first", calls[0][0] == "get")

out, _ = run(["gdocs", "append", "--tab=t.1", "ID", "Neu"])
req = last_request("insertText")
check("append --tab targets that tab and its own end",
      req["location"] == {"index": 5, "tabId": "t.1"}, str(req["location"]))

# indices count UTF-16 units, so an astral character counts twice
out, _ = run(["gdocs", "append", "ID", "a🙂b"])
check("append counts UTF-16 units, not code points", "4 chars at [18, 22)" in out, out.strip())
check("utf16_len agrees", gdocs.utf16_len("a🙂b") == 4 and len("a🙂b") == 3)

out, _ = run(["gdocs", "insert", "ID", "7", "X"])
req = last_request("insertText")
check("insert uses the given index", req["location"] == {"index": 7} and req["text"] == "X")
check("insert does not read the document first",
      not any(c[0] == "get" for c in calls), str([c[0] for c in calls]))

out, _ = run(["gdocs", "replace", "ID", "alt", "neu"])
req = last_request("replaceAllText")
check("replace matches case by default", req["containsText"] == {"text": "alt", "matchCase": True})
check("replace spans every tab by default", "tabsCriteria" not in req, str(req))
check("replace reports the count", "3 occurrence(s)" in out, out.strip())

run(["gdocs", "replace", "--tab=t.1", "ID", "alt", "neu"])
check("replace --tab narrows to that tab",
      last_request("replaceAllText")["tabsCriteria"] == {"tabIds": ["t.1"]})

out, _ = run(["gdocs", "delete", "ID", "7", "19"])
check("delete sends an end-exclusive range",
      last_request("deleteContentRange")["range"] == {"startIndex": 7, "endIndex": 19})
check("delete reports the range", "deleted [7, 19)" in out, out.strip())

out, _ = run(["gdocs", "style", "ID", "1", "7", "HEADING_2"])
req = last_request("updateParagraphStyle")
check("style sets the named style", req["paragraphStyle"] == {"namedStyleType": "HEADING_2"})
check("style touches only that field", req["fields"] == "namedStyleType")

out, _ = run(["gdocs", "format", "ID", "1", "7", '{"bold":true,"italic":false}'])
req = last_request("updateTextStyle")
check("format passes the style through", req["textStyle"] == {"bold": True, "italic": False})
check("format lists exactly the given fields", req["fields"] == "bold,italic", req["fields"])

run(["gdocs", "format", "ID", "1", "7", '{"link":{"url":"https://example.com"}}'])
req = last_request("updateTextStyle")
check("format writes a link as a text style",
      req["textStyle"]["link"] == {"url": "https://example.com"} and req["fields"] == "link")

run(["gdocs", "format", "ID", "1", "7", "{}"])
check("format refuses an empty style",
      isinstance(LAST_EXIT, str) and "non-empty style object" in LAST_EXIT, str(LAST_EXIT)[:60])
check("format writes nothing when refused", not any(c[0] == "batchUpdate" for c in calls))

# the batch escape hatch: rising indices are the classic silent mistake
_, err = run(["gdocs", "batch", "ID",
              '[{"insertText":{"location":{"index":5},"text":"a"}},'
              ' {"insertText":{"location":{"index":40},"text":"b"}}]'])
check("batch warns on rising indices", "WARNING" in err and "[5, 40]" in err, err.strip()[:70])

_, err = run(["gdocs", "batch", "ID",
              '[{"insertText":{"location":{"index":40},"text":"b"}},'
              ' {"insertText":{"location":{"index":5},"text":"a"}}]'])
check("back-to-front order is silent", "WARNING" not in err, err.strip()[:70])

_, err = run(["gdocs", "batch", "ID",
              '[{"deleteContentRange":{"range":{"startIndex":30,"endIndex":40}}},'
              ' {"updateTextStyle":{"range":{"startIndex":1,"endIndex":5},"textStyle":{},'
              '"fields":"bold"}}]'])
check("ranges count as indices too, descending is fine", "WARNING" not in err, err.strip()[:70])

_, err = run(["gdocs", "batch", "ID", '[{"updateDocumentStyle":{"documentStyle":{}}}]'])
check("index-free requests never warn", "WARNING" not in err)

# TabProperties.index is a tab's position among its siblings, not a document
# offset – counting it would warn about an ordering that does not exist
_, err = run(["gdocs", "batch", "ID",
              '[{"addDocumentTab":{"tabProperties":{"title":"A","index":0}}},'
              ' {"addDocumentTab":{"tabProperties":{"title":"B","index":1}}}]'])
check("a tab's own index is not a document position", "WARNING" not in err, err.strip()[:70])

# ...while a table request's nested location still counts
_, err = run(["gdocs", "batch", "ID",
              '[{"insertTableRow":{"tableCellLocation":{"tableStartLocation":{"index":5}}}},'
              ' {"insertText":{"location":{"index":90},"text":"x"}}]'])
check("a nested table location still counts", "WARNING" in err and "[5, 90]" in err,
      err.strip()[:70])

# an insert with no fixed index cannot be out of order
_, err = run(["gdocs", "batch", "ID",
              '[{"insertText":{"endOfSegmentLocation":{},"text":"a"}},'
              ' {"insertText":{"endOfSegmentLocation":{},"text":"b"}}]'])
check("end-of-segment inserts never warn", "WARNING" not in err, err.strip()[:70])

# a bare -- ends flag parsing, so content may start with --tab=
run(["gdocs", "replace", "ID", "--", "--tab=literal", "ersetzt"])
req = last_request("replaceAllText")
check("-- lets content start with --tab=",
      req["containsText"]["text"] == "--tab=literal" and req["replaceText"] == "ersetzt",
      str(req)[:60])
check("-- does not leak a tabId", "tabsCriteria" not in req)

run(["gdocs", "replace", "--tab=t.1", "ID", "--", "--tab=literal", "x"])
check("a real --tab still applies before the terminator",
      last_request("replaceAllText")["tabsCriteria"] == {"tabIds": ["t.1"]})

out, _ = run(["gdocs", "batch", "ID", '[{"insertText":{"location":{"index":5},"text":"a"}}]'])
check("batch prints the replies", json.loads(out)[0]["replaceAllText"]["occurrencesChanged"] == 3)

# a tab id that is not there must name the ones that are, not edit the wrong tab
run(["gdocs", "get", "--tab=nope", "ID"])
check("unknown tab is refused by name",
      isinstance(LAST_EXIT, str) and "'t.0'" in LAST_EXIT and "'t.1'" in LAST_EXIT,
      str(LAST_EXIT)[:60])

# missing arguments must explain themselves, not raise IndexError
for cmd, need in (("append", 1), ("insert", 2), ("replace", 2), ("delete", 2),
                  ("style", 3), ("format", 3), ("batch", 1)):
    run(["gdocs", cmd, "ID"])
    check(f"{cmd} reports missing arguments",
          isinstance(LAST_EXIT, str) and f"expected {need} argument" in LAST_EXIT,
          str(LAST_EXIT)[:50])

# --tab=$UNSET expands to --tab= : writing to the first tab is the wrong answer
run(["gdocs", "append", "--tab=", "ID", "x"])
check("an empty --tab= is refused, not treated as the first tab",
      isinstance(LAST_EXIT, str) and "is empty" in LAST_EXIT, str(LAST_EXIT)[:40])
check("nothing was written to any tab", not any(sent), str(sent))

run(["gdocs", "append", "--dryrun", "ID", "x"])
check("a mistyped --dry-run is refused here too",
      isinstance(LAST_EXIT, str) and "unknown option" in LAST_EXIT, str(LAST_EXIT)[:40])
check("and no edit went through", not any(sent), str(sent))

# --dry-run must show the index it really computed, not a guess
# the read path no longer passes num_retries per call – the service carries it,
# which is what covers in-process callers who never go through send()
import googleapiclient.http as _ghttp  # noqa: E402

_seen = []
_orig_execute = _ghttp.HttpRequest.execute
_ghttp.HttpRequest.execute = lambda self, http=None, num_retries=0: _seen.append(num_retries)
_probe = object.__new__(gauth.RetryingRequest)
_probe.execute()
_probe.execute(num_retries=0)
_ghttp.HttpRequest.execute = _orig_execute
check("a service request retries by default", _seen[0] == gauth.RETRIES, str(_seen))
check("an explicit num_retries still wins", _seen[1] == 0, str(_seen))

_built = {}
_real_build, _real_creds = gdocs.build, gdocs.credentials
gdocs.build = lambda *a, **kw: (_built.update(kw)
                                 or type("S", (), {"spreadsheets": lambda s: "svc",
                                                   "documents": lambda s: "svc"})())
gdocs.credentials = lambda: "creds"
REAL_API()
gdocs.build, gdocs.credentials = _real_build, _real_creds
check("api() hands out a retrying service",
      _built.get("requestBuilder") is gauth.RetryingRequest, str(_built.get("requestBuilder")))

out, _ = run(["gdocs", "append", "--dry-run", "ID", "Neu"])
shown = json.loads(out)
check("dry-run append shows the computed index",
      shown["body"]["requests"][0]["insertText"]["location"] == {"index": 18}, out[:80])
check("dry-run append sends nothing", not any(sent), str(sent))
check("dry-run append still read the document", any(c[0] == "get" for c in calls))

out, _ = run(["gdocs", "create", "--dry-run", "Neu"])
check("dry-run create leaves no document behind",
      json.loads(out)["body"] == {"title": "Neu"} and not any(sent), out[:50])

out, _ = run(["gdocs", "style", "--dry-run", "--tab=t.1", "ID", "1", "7", "HEADING_2"])
req = json.loads(out)["body"]["requests"][0]["updateParagraphStyle"]
check("dry-run keeps the tab in the previewed range",
      req["range"]["tabId"] == "t.1" and not any(sent), out[:60])

out, _ = run(["gdocs", "append", "ID", "Neu"])
check("without --dry-run the edit really goes", any(sent), str(sent))

# a hand-typed argument is normal input, so a bad one must not raise
run(["gdocs", "batch", "ID", "{oops"])
check("malformed JSON is one line",
      isinstance(LAST_EXIT, str) and "invalid JSON" in LAST_EXIT, str(LAST_EXIT)[:60])
run(["gdocs", "delete", "ID", "x", "5"])
check("a non-numeric index is one line",
      isinstance(LAST_EXIT, str) and "whole number" in LAST_EXIT, str(LAST_EXIT)[:60])
check("nothing was sent for either", not any(c[0] == "batchUpdate" for c in calls))

# a transient 503 must not become an edit that silently never happened
run(["gdocs", "append", "ID", "Neu"])
check("a gdocs write asks the library to retry",
      retries and retries[-1] == gauth.RETRIES, str(retries))

# an API error must stay one readable line: Google answers a bad id with a full
# HTML page, and a raw traceback would dump kilobytes into the caller's output
class Resp:
    status = 403
    reason = "Forbidden"


class Failing(Docs):
    def __init__(self, err):
        super().__init__(TAB_DOC)
        self.err = err

    def get(self, **kw):
        raise self.err


def run_failing(argv, err):
    global LAST_EXIT
    LAST_EXIT = None
    gdocs.api = lambda: Failing(err)
    out, errout = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errout):
        try:
            gdocs.main()
        except SystemExit as e:
            LAST_EXIT = e.code
    return out.getvalue(), errout.getvalue()


run_failing(["gdocs", "get", "ID"],
            HttpError(Resp(), b'{"error": {"message": "Docs API has not been used"}}'))
check("an API error exits with one line",
      isinstance(LAST_EXIT, str) and LAST_EXIT == "HTTP 403: Docs API has not been used",
      str(LAST_EXIT)[:70])

run_failing(["gdocs", "get", "ID"], HttpError(Resp(), b"<!DOCTYPE html><html>" + b"x" * 5000))
check("an HTML error page is summarised, not printed",
      isinstance(LAST_EXIT, str) and len(LAST_EXIT) < 200 and "HTML error page" in LAST_EXIT,
      f"{len(str(LAST_EXIT))} chars")

DEAD = ("no connection to docs.googleapis.com over IPv6 or IPv4 within 10s – "
        "is the network down?")
run_failing(["gdocs", "get", "ID"], gauth.Unreachable(gauth.errno.EHOSTUNREACH, DEAD))
check("a dead network exits with one line, not a traceback", LAST_EXIT == DEAD, str(LAST_EXIT))

OFFLINE = "cannot resolve docs.googleapis.com – is the network down?"
try:
    try:
        raise gauth.Unresolvable(gauth.socket.EAI_NONAME, OFFLINE)
    except OSError:
        raise httplib2.ServerNotFoundError("Unable to find the server at docs.googleapis.com")
except httplib2.ServerNotFoundError as err:
    wrapped = err
run_failing(["gdocs", "get", "ID"], wrapped)
check("offline too, dug out from under httplib2's wrapping", LAST_EXIT == OFFLINE, str(LAST_EXIT))
try:
    run_failing(["gdocs", "get", "ID"], RuntimeError("a bug"))
    escaped = False
except RuntimeError:
    escaped = True
check("while any other error still surfaces whole, traceback and all", escaped)

# the empty id that produced that HTML page in the first place
run(["gdocs", "index", ""])
check("an empty document id is refused up front",
      isinstance(LAST_EXIT, str) and "no document id given" in LAST_EXIT, str(LAST_EXIT)[:50])

# the scope preflight replaces Google's opaque 403 with the actual fix
sheets_only = use_token(scopes=[gauth.SHEETS_SCOPE])
gdocs.credentials = lambda: "creds"
gdocs.build = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("built without the scope"))
try:
    REAL_API()
    exit_msg = None
except gauth.ToolError as e:
    exit_msg = str(e)
check("api() refuses a token without the Docs scope",
      exit_msg is not None and "no Google Docs scope" in exit_msg, str(exit_msg)[:60])
check("the refusal names auth.py as the fix", "auth.py" in (exit_msg or ""))

both = use_token(scopes=[gauth.SHEETS_SCOPE, gauth.DOCS_SCOPE])


class Built:
    def documents(self):
        return "documents-resource"


gdocs.build = lambda *a, **kw: Built()
check("api() proceeds once the scope is there", REAL_API() == "documents-resource")

for path in (token_path, sheets_only, both):
    if os.path.exists(path):
        os.unlink(path)

# Same for Document – a mistyped tab id is the likeliest in-process mistake
def direct(fn):
    try:
        return "ok", fn()
    except gauth.ToolError as e:
        return "ToolError", str(e)
    except SystemExit as e:
        return "SystemExit", str(e.code)


print("\n--- Document, called directly ---")
use_token()
doc = gdocs.Document("ID", service=Docs(TAB_DOC))
check("Document.api() hands back the service it drives", doc.api() is doc.service)

kind, msg = direct(lambda: gdocs.Document("", service=Docs(TAB_DOC)))
check("an empty id raises instead of exiting", kind == "ToolError", f"{kind}: {str(msg)[:40]}")

wrong = gdocs.Document("ID", service=Docs(TAB_DOC), tab="t.nope")
kind, msg = direct(lambda: wrong.text())
check("a mistyped tab raises instead of exiting", kind == "ToolError", f"{kind}: {str(msg)[:40]}")

kind, msg = direct(lambda: doc.format(1, 5, {}))
check("an empty style raises instead of exiting", kind == "ToolError", f"{kind}: {str(msg)[:40]}")

check("text returns the selected tab's text", doc.text() == "Titel\nAbsatz eins\n", repr(doc.text()))
check("end returns the tab's end index", doc.end() == 19, str(doc.end()))
check("tabs lists the whole tree", [t[0] for t in doc.tabs()] == ["t.0", "t.1"])
check("append reports the range it wrote", doc.append("Neu") == (18, 21), str(doc.append("Neu")))

# --tab names a tab inside an existing document, so it means nothing to whoami or
# create. Swallowing it would suggest create had placed content in a tab.
for cmd, argv in (("whoami", ["gdocs", "whoami", "--tab=t.0"]),
                  ("create", ["gdocs", "create", "Titel", "--tab=t.0"])):
    run(argv)
    check(f"--tab is refused on `{cmd}`",
          isinstance(LAST_EXIT, str) and "--tab= does not apply" in LAST_EXIT,
          str(LAST_EXIT)[:60])
run(["gdocs", "whoami"])
check("whoami still works without it", LAST_EXIT is None, str(LAST_EXIT)[:60])

# --- comments: the Docs API's own threads, placed by their anchors --------------------
print("\n--- comments ---")


def runs(start, *parts, style="NORMAL_TEXT"):
    """A paragraph of text runs and one-unit chips, indexed as the Docs API counts."""
    elements, at = [], start
    for part in parts:
        width = gdocs.utf16_len(part) if isinstance(part, str) else 1
        elements.append({"startIndex": at, "endIndex": at + width,
                         **({"textRun": {"content": part}} if isinstance(part, str) else part)})
        at += width
    return {"startIndex": start, "endIndex": at,
            "paragraph": {"elements": elements, "paragraphStyle": {"namedStyleType": style}}}


def anchors(**spans):
    """commentAnchors as a tab carries them: a map from anchor id to its ranges."""
    return {f"kix.{name}": {"anchorId": f"kix.{name}",
                            "ranges": [{"startIndex": s, "endIndex": e} for s, e in ranges]}
            for name, ranges in spans.items()}


def post(created, text="", **extra):
    return {"content": text, "createTime": created, "updateTime": created,
            "author": {"displayName": extra.pop("author", "Alex")}, **extra}


def thread(cid, created, text, anchor=None, quoted=None, status="OPEN", replies=()):
    return {"commentId": cid, "status": status, "headPost": post(created, text),
            "replies": list(replies),
            **({"anchorId": f"kix.{anchor or cid}"} if anchor is not False else {}),
            **({"plainTextQuote": quoted} if quoted is not None else {})}


DOC_THREADS = [
    thread("emoji", "2026-09-14T10:00:00.000Z", "Nach Emoji & <b>", quoted="Wachstum", replies=[
        {"postId": "r1", **post("2026-09-14T10:08:00.000Z", "Antwort", author="Kai")},
        {"postId": "r2", **post("2026-09-14T10:09:00.000Z", commentAction="RESOLVE",
                                author="Kai")},
        {"postId": "r3", **post("2026-09-14T10:09:30.000Z", deleted=True)}]),
    thread("span", "2026-09-14T10:01:00.000Z", "Über zwei", quoted="A\nAnfang"),
    thread("cell", "2026-09-14T10:02:00.000Z", "In Tabelle", quoted="Kosten alt"),
    thread("chip", "2026-09-14T10:03:00.000Z", "Mit Chip", quoted="Frag Kai dazu"),
    thread("second", "2026-09-14T10:04:00.000Z", "Zweiter Tab", quoted="zweiten"),
    thread("image", "2026-09-14T10:05:00.000Z", "Auf Bild"),
    thread("child", "2026-09-14T10:06:00.000Z", "Im Kind", quoted="Kind"),
    thread("two", "2026-09-14T10:07:00.000Z", "Zwei Stücke"),
    thread("foot", "2026-09-14T10:07:30.000Z", "In der Fußnote", quoted="Fu&#223;"),
    thread("deleted", "2026-09-14T10:08:00.000Z", "Weg damit", quoted="gel&#246;scht"),
    thread("emptied", "2026-09-14T10:09:00.000Z", "Leer gelaufen"),
    thread("done", "2026-09-14T10:10:00.000Z", "Erledigt", status="RESOLVED"),
    thread("file", "2026-09-14T10:11:00.000Z", "Ohne Text", anchor=False),
]
COMMENT_DOC = {"title": "Kommentare", "comments": DOC_THREADS, "tabs": [
    {"tabProperties": {"tabId": "t.0", "title": "Eins"}, "documentTab": {
        "commentAnchors": anchors(emoji=[(19, 27)], span=[(34, 42)], cell=[(47, 53)],
                                  chip=[(55, 66)], two=[(29, 33), (1, 6)], emptied=[(5, 5)],
                                  done=[(1, 6)]),
        "body": {"content": [
            {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
            runs(1, "Titel\n", style="HEADING_1"),                       # [1, 7)
            runs(7, "🚀 Ziel ist Wachstum.\n"),                           # Wachstum at [19, 27)
            runs(29, "Ende A\n"),                                        # A at 34
            runs(36, "Anfang B\n"),                                      # Anfang ends at 42
            {"startIndex": 45, "endIndex": 55, "table": {"tableRows": [{"tableCells": [
                {"content": [runs(47, "Kosten\n")]}]}]}},                # Kosten at [47, 53)
            runs(55, "Frag ", {"person": {"personProperties": {"name": "Kai"}}}, " dazu\n"),
        ]}}},
    {"tabProperties": {"tabId": "t.1", "title": "Zwei"}, "documentTab": {
        "commentAnchors": {**anchors(second=[(9, 16)], image=[(27, 28)]),
                           # Measured: a footnote's anchor names its segment.
                           "kix.foot": {"anchorId": "kix.foot", "ranges": [
                               {"segmentId": "kix.fn", "startIndex": 1, "endIndex": 4}]}},
        "footnotes": {"kix.fn": {"content": [runs(1, "Fußnote\n")]}},
        "body": {"content": [
            {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
            runs(1, "Text im zweiten Tab.\n"),                          # zweiten at [9, 16)
            runs(22, "Bild ", {"inlineObjectElement": {"inlineObjectId": "kix.1"}}, " hier\n"),
        ]}},                                                             # image [27, 28)
     "childTabs": [{"tabProperties": {"tabId": "t.2", "title": "Kind"}, "documentTab": {
         "commentAnchors": anchors(child=[(1, 5)]),
         "body": {"content": [runs(1, "Kind\n")]}}}]},
]}

MADE = {"commentId": "new", "status": "OPEN", "plainTextQuote": "Wachstum",
        "headPost": post("2026-09-15T08:00:00.000Z", "Bitte prüfen")}


class Threaded(Docs):
    """The Docs API with threads: reads keep their request, writes answer like Google's."""

    def __init__(self, doc=COMMENT_DOC):
        super().__init__(doc)
        self.reads = []

    def get(self, **kw):
        request = super().get(**kw)
        self.reads.append(request)
        return request

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        kinds = [next(iter(r)) for r in kw["body"]["requests"]]
        replies = [{"insertComment": {"commentThread": MADE}} if k == "insertComment" else
                   {"addCommentReply": {"post": {"postId": "p1"}}} for k in kinds]
        return Exec({"replies": replies}, body=kw.get("body"))


def crun(argv, docs=None):
    return run(argv, docs=docs or Threaded())


docs = Threaded()
out, err = crun(["gdocs", "comments", "--json", "--all", "ID"], docs)
listed = json.loads(out)
placed = {c["id"]: c for c in listed}


def where(cid):
    c = placed[cid]
    return c["placement"], c["tab_id"], c["start"], c["end"], c["passage"]


check("a thread after an emoji gets the range the Docs API counts, its text cut in UTF-16",
      where("emoji") == ("text", "t.0", 19, 27, "Wachstum"), str(where("emoji")))
check("a thread across two paragraphs reads the break between them as a newline",
      where("span") == ("text", "t.0", 34, 42, "A\nAnfang"), str(where("span")))
check("a thread in a table cell is found inside it",
      where("cell") == ("text", "t.0", 47, 53, "Kosten"), str(where("cell")))
check("a person chip reads as the name it shows",
      where("chip") == ("text", "t.0", 55, 66, "Frag Kai dazu"), str(where("chip")))
check("a thread in another tab names that tab",
      where("second") == ("text", "t.1", 9, 16, "zweiten") and placed["second"]["tab"] == "Zwei",
      str(where("second")))
check("a thread on an image alone covers its one index",
      where("image") == ("text", "t.1", 27, 28, gdocs.OBJECT), str(where("image")))
check("a thread in a child tab is found there",
      where("child") == ("text", "t.2", 1, 5, "Kind"), str(where("child")))
check("an anchor of several pieces spans them all, each piece listed in order",
      where("two") == ("text", "t.0", 1, 33, "Titel … Ende")
      and placed["two"]["ranges"] == [[1, 6], [29, 33]], str(placed["two"]["ranges"]))
overlap = {"title": "Überlappend", "comments": [thread("over", "2026-09-14T10:00:00.000Z", "Ü")],
           "tabs": [{"tabProperties": {"tabId": "t.0", "title": "Eins"}, "documentTab": {
               "commentAnchors": anchors(over=[(1, 12), (3, 5)]),
               "body": {"content": [{"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
                                    runs(1, "Titel und mehr\n")]}}}]}
out, _ = crun(["gdocs", "comments", "--json", "--all", "ID"], Threaded(overlap))
over = json.loads(out)[0]
check("an anchor whose pieces overlap ends where the furthest piece ends, not the last to start",
      (over["start"], over["end"]) == (1, 12), str((over["start"], over["end"])))
check("a thread in a footnote is cut from the footnote and says so, its indices counted there",
      where("foot") == ("text", "t.1", 1, 4, "Fuß")
      and placed["foot"]["segment"] == "footnote kix.fn",
      f"{where('foot')} {placed['foot']['segment']}")
check("a thread whose anchor no tab lists had its text deleted",
      where("deleted") == ("deleted", None, None, None, None), str(where("deleted")))
check("so did one whose anchor is left with nothing in it",
      placed["emptied"]["placement"] == "deleted", placed["emptied"]["placement"])
check("a resolved thread keeps its place", where("done")[:4] == ("text", "t.0", 1, 6)
      and placed["done"]["resolved"] is True, str(where("done")))
check("a comment without an anchor claims no text", placed["file"]["placement"] == "none")
check("the quote is unescaped, the post itself left as written",
      placed["deleted"]["quoted"] == "gelöscht" and placed["emoji"]["text"] == "Nach Emoji & <b>",
      f"{placed['deleted']['quoted']!r} {placed['emoji']['text']!r}")
check("a deleted reply is dropped, the resolving one kept as an action",
      [(r["id"], r["action"]) for r in placed["emoji"]["replies"]]
      == [("r1", None), ("r2", "resolve")], str(placed["emoji"]["replies"]))
check("a thread counts as modified when its last post was",
      placed["emoji"]["modified"] == "2026-09-14T10:09:30.000Z", placed["emoji"]["modified"])
check("threads are listed newest first", [c["id"] for c in listed][:2] == ["file", "done"],
      str([c["id"] for c in listed][:3]))
check("a listing is one read and writes nothing",
      [name for name, _ in calls] == ["get"] and not any(sent), str([n for n, _ in calls]))
check("the read takes every tab's content, with inline suggestions, which the comments need",
      calls[0][1].get("includeTabsContent") is True
      and calls[0][1].get("suggestionsViewMode") == "SUGGESTIONS_INLINE"
      and "fields" not in calls[0][1], str(calls[0][1]))
from googleapiclient.discovery import build as offline_build  # noqa: E402
offline = offline_build("docs", "v1", developerKey="offline", static_discovery=True).documents()
uri = gcomments.including_comments(offline.get(
    documentId="D", includeTabsContent=True, suggestionsViewMode="SUGGESTIONS_INLINE")).uri
check("on a request the library built, the parameter joins the others it carries",
      uri.count("?") == 1 and uri.endswith("&commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED")
      and "suggestionsViewMode=SUGGESTIONS_INLINE" in uri and "includeTabsContent=true" in uri,
      uri)
check("and asks for the threads by a parameter the old client library does not know",
      docs.reads[0].uri.endswith("commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED")
      and "commentsViewMode" not in calls[0][1], docs.reads[0].uri)

out, err = crun(["gdocs", "comments", "ID"])
check("the listing names the tab the way --tab takes it, then the range",
      "'Eins' (--tab=t.0) [19, 27)  open  id=emoji" in out, out[:60])
check("it prints the text a thread is on, and what it was made on where that differs",
      "on 'Kosten', made on 'Kosten alt'" in out and "on 'Wachstum'\n" in out,
      out[out.find("id=cell"):][:80])
trimmed = gdocs.comment_lines({**placed["cell"], "passage": "weite ", "quoted": "weite"})
check("a quote Google trimmed is no change to report", not any("made on" in l for l in trimmed),
      str(trimmed[:2]))
check("a footnote thread prints its segment before the range",
      "'Zwei' (--tab=t.1) footnote kix.fn [1, 4)  open  id=foot" in out,
      out[out.find("id=foot") - 50:][:60])
check("an anchor of several pieces prints each",
      "[1, 6) [29, 33)  open  id=two" in out, out[out.find("id=two") - 30:][:50])
check("a deleted thread says so, and what it was made on",
      "(its text was deleted)  open  id=deleted" in out and "made on 'gelöscht'" in out,
      out[out.find("id=deleted") - 25:][:80])
check("resolved threads are left out by default, and counted on stderr",
      "id=done" not in out and "1 resolved thread(s) not shown" in err, err.strip())
out, _ = crun(["gdocs", "comments", "--all", "ID"])
check("--all prints a resolved thread where it is",
      "'Eins' (--tab=t.0) [1, 6)  resolved  id=done" in out, out[out.find("id=done") - 40:][:60])
kind, got = direct(lambda: gdocs.Document("ID", service=Threaded()).comments())
check("Document.comments() returns the placed threads in-process",
      kind == "ok" and {c["id"]: c["placement"] for c in got}["span"] == "text", f"{kind}")

check("text_in cuts inside a run in UTF-16 units, past an emoji",
      gdocs.text_in(gdocs.paragraphs_in(gdocs.tabs_of(COMMENT_DOC)[0][2]), 10, 14) == "Ziel",
      repr(gdocs.text_in(gdocs.paragraphs_in(gdocs.tabs_of(COMMENT_DOC)[0][2]), 10, 14)))

# Writing: a thread of its own, a reply and resolving or reopening as a reply with the action.
out, _ = crun(["gdocs", "comment", "ID", "19", "27", "Bitte", "prüfen"])
check("comment starts a thread on the range given, words joined",
      calls[-1][1]["body"]["requests"] == [{"insertComment": {
          "range": {"startIndex": 19, "endIndex": 27}, "content": "Bitte prüfen"}}],
      str(calls[-1][1]["body"]))
check("and says what it did, with the text the thread landed on",
      out.strip() == "commented on [19, 27)  id=new  on 'Wachstum'", out.strip())
crun(["gdocs", "comment", "--tab=t.1", "ID", "9", "16", "x"])
check("--tab places the thread in that tab",
      calls[-1][1]["body"]["requests"][0]["insertComment"]["range"]
      == {"startIndex": 9, "endIndex": 16, "tabId": "t.1"}, str(calls[-1][1]["body"]))
for argv, why in ((["gdocs", "comment", "ID", "19", "19", "x"], "is empty – Google widens"),
                  (["gdocs", "comment", "ID", "19", "27", " "], "the text is empty"),
                  (["gdocs", "comment", "ID", "19", "27"], "expected 3 argument")):
    crun(argv)
    check(f"{' '.join(argv[1:])} is refused before anything is sent: {why}",
          isinstance(LAST_EXIT, str) and why in LAST_EXIT and not calls, str(LAST_EXIT)[:60])
out, _ = crun(["gdocs", "comment", "--dry-run", "ID", "19", "27", "x"])
check("comment honours --dry-run",
      "insertComment" in json.loads(out)["body"]["requests"][0] and not any(sent), out[:60])
kind, got = direct(lambda: gdocs.Document("ID", service=Threaded()).comment(19, 27, "x"))
check("in-process, comment() returns the thread as `comments` lists it",
      kind == "ok" and (got["id"], got["start"], got["end"], got["passage"])
      == ("new", 19, 27, "Wachstum"), f"{kind}: {got}")

out, _ = crun(["gdocs", "reply", "ID", "emoji", "Passt", "so"])
check("reply answers the thread on this document through the Docs API",
      calls[-1][1]["body"]["requests"] == [{"addCommentReply": {
          "commentId": "emoji", "post": {"content": "Passt so"}}}]
      and out.strip() == "replied to comment emoji", str(calls[-1][1]["body"]))
out, _ = crun(["gdocs", "resolve", "ID", "emoji", "Erledigt"])
check("resolve sends the action and the reason given",
      calls[-1][1]["body"]["requests"][0]["addCommentReply"]["post"]
      == {"commentAction": "RESOLVE", "content": "Erledigt"}
      and out.strip() == "resolved comment emoji",
      str(calls[-1][1]["body"]))
docs = Threaded()
out, _ = crun(["gdocs", "resolve", "ID", "done"], docs)
check("resolving a resolved thread sends nothing, as in gsheets",
      "already resolved – nothing sent" in out and [n for n, _ in calls] == ["get"], out.strip())
check("the state read asks for the threads' states alone",
      calls[0][1].get("fields") == "comments(commentId,status)"
      and "commentsViewMode" in docs.reads[0].uri, str(calls[0][1]))
crun(["gdocs", "reopen", "ID", "done"])
check("reopen is the same reply with the other action",
      calls[-1][1]["body"]["requests"][0]["addCommentReply"]["post"] == {"commentAction": "REOPEN"},
      str(calls[-1][1]["body"]))
crun(["gdocs", "resolve", "ID", "nope"])
check("an id the document does not have is refused, pointing at the listing",
      isinstance(LAST_EXIT, str) and "no comment 'nope'" in LAST_EXIT and not any(sent),
      str(LAST_EXIT)[:60])
for argv, why in ((["gdocs", "comments", "--tab=t.1", "ID"], "--tab= does not apply to `comments`"),
                  (["gdocs", "reply", "--tab=t.1", "ID", "emoji", "x"],
                   "--tab= does not apply to `reply`"),
                  (["gdocs", "get", "--json", "ID"], "--json applies to `comments`"),
                  (["gdocs", "get", "--all", "ID"], "--all applies to `comments`"),
                  (["gdocs", "resolve", "ID"], "expected 1 argument")):
    crun(argv)
    check(f"{' '.join(argv[1:3])} is refused: {why}",
          isinstance(LAST_EXIT, str) and why in LAST_EXIT, str(LAST_EXIT)[:60])

print("\n=== export (fake download) ===")
import gexport  # noqa: E402
import gversions  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj << /Type /Pages /Count 1 >>\n2 0 obj << /Type /Page >>\n%%EOF"


class Answer:
    def __init__(self, status=200, body=PDF, kind="application/pdf"):
        self.status_code, self.content, self.headers = status, body, {"content-type": kind}


class Session:
    def __init__(self):
        self.gets = []

    def get(self, url, params=None, timeout=None):
        self.gets.append((url, params))
        return Answer()


DRIVE_RO = "https://www.googleapis.com/auth/drive.readonly"
session = Session()
real_session, gversions.oauth_session = gversions.oauth_session, lambda: session
use_token(scopes=[gauth.DOCS_SCOPE, DRIVE_RO])
out_pdf = os.path.join(SCRATCH, "doc.pdf")
out, _ = run(["gdocs", "export", "DOC", out_pdf])
check("export downloads the first tab by its id and names its page count",
      session.gets and session.gets[-1][1] == {"id": "DOC", "exportFormat": "pdf", "tab": "t.0"}
      and "tab 'Erste'" in out and "1 page(s)" in out and open(out_pdf, "rb").read() == PDF,
      out.strip() or str(LAST_EXIT))
out, _ = run(["gdocs", "export", "--tab=t.1", "DOC", out_pdf])
check("--tab exports that tab, a child tab included", session.gets[-1][1].get("tab") == "t.1"
      and "tab 'Kind'" in out, out.strip() or str(LAST_EXIT))
before = len(session.gets)
run(["gdocs", "export", "--tab=t.nope", "DOC", out_pdf])
check("a tab id naming no tab is refused before the download, which would export the first tab",
      "no tab 't.nope'" in str(LAST_EXIT) and len(session.gets) == before, str(LAST_EXIT)[:70])
run(["gdocs", "export", "DOC", os.path.join(SCRATCH, "doc.txt")])
check("a file that is neither .pdf nor .png is refused before the download",
      ".pdf or .png" in str(LAST_EXIT) and len(session.gets) == before, str(LAST_EXIT)[:60])
use_token(scopes=[gauth.DOCS_SCOPE])
run(["gdocs", "export", "DOC", out_pdf])
check("a token without a Drive scope is told how to get one – Google answers it 401",
      "carries no Drive scope" in str(LAST_EXIT) and len(session.gets) == before,
      str(LAST_EXIT)[:70])
use_token(scopes=[gauth.DOCS_SCOPE, "https://www.googleapis.com/auth/drive"])
run(["gdocs", "export", "DOC", out_pdf])
check("the full Drive scope serves as well as the read-only one", LAST_EXIT is None,
      str(LAST_EXIT)[:60])
run(["gdocs", "export", "--rev=3", "DOC", out_pdf])
check("--rev is refused, unmeasured for a document", "gsheets export" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])
check("Document.export gives the bytes, as Client.export does – export_tab adds the title",
      gdocs.Document("DOC", service=Docs(TAB_DOC)).export() == PDF
      and gdocs.Document("DOC", service=Docs(TAB_DOC)).export_tab() == ("Erste", PDF))
check("both CLIs share one export module, so a fix to the download reaches both",
      gdocs.gexport is gexport and gexport.pdf_pages(PDF) == 1)
gversions.oauth_session = real_session
use_token()

print("\nFAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
