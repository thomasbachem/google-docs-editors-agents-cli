#!/usr/bin/env python3
"""Drive gsheets.py's command branches against a fake Sheets API.

No network and no Google account: the token is a throwaway file, so this also
covers `create`, which would otherwise leave a spreadsheet behind that no command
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
import gexport  # noqa: E402
import gsheets  # noqa: E402
import gversions  # noqa: E402

calls = []
fails = []
retries = []
sent = []

# run() swaps gsheets.api for a fake, so the real one is kept to probe it
REAL_API = gsheets.api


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


class Values:
    def update(self, **kw):
        calls.append(("values.update", kw))
        return Exec({"updatedCells": 2}, body=kw.get("body"))

    def append(self, **kw):
        calls.append(("values.append", kw))
        return Exec({"updates": {"updatedCells": 2}}, body=kw.get("body"))

    def get(self, **kw):
        calls.append(("values.get", kw))
        return Exec({"range": "Tab1!A5:C9", "values": [["x"], [], ["y"]]})

    def batchClear(self, **kw):
        calls.append(("values.batchClear", kw))
        return Exec({"clearedRanges": kw["body"]["ranges"]}, body=kw.get("body"))

    def batchGet(self, **kw):
        calls.append(("values.batchGet", kw))
        return Exec({"valueRanges": [{"range": r, "values": [["v", r]]}
                                     for r in kw.get("ranges", [])]})

    def batchUpdate(self, **kw):
        calls.append(("values.batchUpdate", kw))
        cells = sum(len(row) for d in kw["body"]["data"] for row in d.get("values", []))
        return Exec({"totalUpdatedCells": cells}, body=kw.get("body"))


def rule(kind):
    return {"ranges": [{"startRowIndex": 1, "endRowIndex": 10,
                        "startColumnIndex": 0, "endColumnIndex": 1}],
            "booleanRule": {"condition": {"type": kind}}}


A, B, C = rule("NUMBER_GREATER"), rule("NUMBER_LESS"), rule("TEXT_CONTAINS")
PROTECT = {"description": "P", "range": {"startRowIndex": 0, "endRowIndex": 5,
                                         "startColumnIndex": 2, "endColumnIndex": 4}}
# A DimensionGroup's range is a DimensionRange (startIndex/endIndex), never a
# GridRange. The fixture used to spell it the wrong way, agreeing with the bug.
GROUP = {"range": {"dimension": "ROWS", "startIndex": 0, "endIndex": 4}, "depth": 1}

# Objects stacked as a generator re-run leaves them – both kinds verified to
# stack for real on a live sheet. The rules are in the arrangement that makes
# delete order matter: the repeats sit at 1 and 3, so removing them front to
# back would take a B and then C. The duplicate rowGroup stands in for a
# duplicate no delete request can express. One tab is empty.
OBJECT_DOC = {"sheets": [
    {"properties": {"sheetId": 0, "title": "Tab1"},
     "merges": [{"startRowIndex": 0, "endRowIndex": 1,
                 "startColumnIndex": 0, "endColumnIndex": 2}],
     "protectedRanges": [{"protectedRangeId": 7, **PROTECT},
                         {"protectedRangeId": 8, **PROTECT}],
     "conditionalFormats": [A, A, B, B, C],
     "bandedRanges": [{"bandedRangeId": 1, "range": {"startRowIndex": 0, "endRowIndex": 9}}],
     "rowGroups": [GROUP, GROUP],
     "data": [{"rowMetadata": [{"pixelSize": 21}, {"pixelSize": 21},
                               {"pixelSize": 45}, {"pixelSize": 21},
                               {"pixelSize": 21, "hiddenByUser": True}],
               "columnMetadata": [{"pixelSize": 100}, {"pixelSize": 100}]}]},
    {"properties": {"sheetId": 1, "title": "Leer"}},
]}


class Sheets:
    def __init__(self, locale="de_DE"):
        self.locale = locale

    def create(self, body=None):
        calls.append(("create", body))
        return Exec({"spreadsheetUrl": "https://docs.google.com/spreadsheets/d/FAKEID/edit"},
                    body=body)

    def get(self, **kw):
        calls.append(("get", kw))
        if "protectedRanges" in (kw.get("fields") or ""):
            return Exec(OBJECT_DOC)
        if kw.get("includeGridData"):
            cell = {"formattedValue": "Beleg",
                    "hyperlink": "https://example.com/a",
                    "userEnteredFormat": {"textFormat": {
                        "link": {"uri": "https://example.com/a"}}},
                    "textFormatRuns": None}
            return Exec({"sheets": [{
                "properties": {"title": "Tab1"},
                "data": [{"startRow": i * 10, "startColumn": 0,
                          "rowData": [{"values": [cell]}]}
                         for i in range(len(kw.get("ranges") or ["A1"]))],
            }]})
        return Exec({
            "properties": {"title": "T", "locale": self.locale},
            "sheets": [{"properties": {"title": "Tab1", "sheetId": 7,
                                       "gridProperties": {"rowCount": 10, "columnCount": 3}}},
                       {"properties": {"title": "Tab2", "sheetId": 8,
                                       "gridProperties": {"rowCount": 10, "columnCount": 3}}}],
        })

    def values(self):
        return Values()

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        return Exec({"replies": [{}]}, body=kw.get("body"))


def use_token(email="tester@example.com", source="id_token"):
    """Point the shared auth module at a throwaway token, so tests never read
    the real one – gsheets reads the account through gauth."""
    fd, path = tempfile.mkstemp(suffix=".json", dir=SCRATCH)
    with os.fdopen(fd, "w") as f:
        json.dump({"email": email, "email_source": source}, f)
    gauth.TOKEN = path
    fd, spath = tempfile.mkstemp(suffix=".json", dir=SCRATCH)
    with os.fdopen(fd, "w") as f:
        json.dump({"installed": {"project_id": "test-project-42"}}, f)
    gauth.SECRETS = spath
    return path


LAST_EXIT = None


def run(argv, locale="de_DE", sheets=None):
    global LAST_EXIT
    LAST_EXIT = None
    calls.clear()
    retries.clear()
    sent.clear()
    gsheets.api = lambda: sheets or Sheets(locale)
    out, err = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            gsheets.main()
        except SystemExit as e:
            LAST_EXIT = e.code
    return out.getvalue(), err.getvalue()


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + detail) if detail else ''}")
    if not cond:
        fails.append(name)


print("=== gsheets.py branches (fake API) ===")
token_path = use_token()

out, _ = run(["gsheets", "whoami"])
check("whoami prints the account", out.splitlines()[0] == "tester@example.com",
      out.splitlines()[0])
check("and the project, so nothing opens the credential file to learn it",
      "project: test-project-42" in out, out.splitlines()[-1])

out, err = run(["gsheets", "create", "My Sheet"])
check("create prints the URL", "spreadsheets/d/FAKEID" in out)
# a caller doing `url=$(gsheets create …)` must get the URL and nothing else
check("create keeps stdout to the URL alone",
      out.strip() == "https://docs.google.com/spreadsheets/d/FAKEID/edit", repr(out))
check("create names the account on stderr",
      "created in the Drive of tester@example.com" in err, repr(err))
check("create passes the title verbatim", calls[0][1] == {"properties": {"title": "My Sheet"}})

out, _ = run(["gsheets", "info", "ID"])
check("info prints the locale", "locale=de_DE" in out)
check("info prints tab and sheetId", "'Tab1'" in out and "sheetId=7" in out)

for flag, render in (("--formulas", "FORMULA"), ("--unformatted", "UNFORMATTED_VALUE")):
    run(["gsheets", "get", flag, "ID", "A1:B2"])
    one = calls[-1][1].get("valueRenderOption")
    run(["gsheets", "json", flag, "ID", "A1:B2", "C1"])
    many = calls[-1][1].get("valueRenderOption")
    check(f"{flag} asks for {render}, one range or several", one == many == render,
          f"{one} / {many}")
run(["gsheets", "get", "ID", "A1"])
check("without either, values come as the sheet shows them",
      "valueRenderOption" not in calls[-1][1], str(calls[-1][1]))
run(["gsheets", "get", "--formulas", "--unformatted", "ID", "A1"])
check("the two renderings are refused together", "pick one" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])
run(["gsheets", "cells", "--formulas", "ID", "A1"])
check("and off `get` and `json`, pointing `cells` at its own fields",
      "userEnteredValue" in str(LAST_EXIT), str(LAST_EXIT)[:70])


class Raw(Values):
    def get(self, **kw):
        calls.append(("values.get", kw))
        return Exec({"range": "Tab1!A1:C1", "values": [[0.125, True, "=A1*2"]]})


class RawSheets(Sheets):
    def values(self):
        return Raw()


out, _ = run(["gsheets", "get", "--unformatted", "ID", "A1:C1"], sheets=RawSheets())
check("a raw number or boolean prints as JSON spells it, not as Python's repr",
      out.strip() == "0.125\ttrue\t=A1*2", repr(out))

run(["gsheets", "update", "ID", "B10", "Dani"])
check("a bare word for update names the shape it wants, not just the JSON error",
      "invalid JSON" in str(LAST_EXIT) and '[["a", "b"]' in str(LAST_EXIT), str(LAST_EXIT)[:90])
run(["gsheets", "update", "ID", "B10", '"Dani"'])
check("valid JSON of another shape is refused before any call, naming the shape",
      "2-D array" in str(LAST_EXIT) and not calls, str(LAST_EXIT)[:90])
check("Client.note_many is notes under the command's name",
      callable(getattr(gsheets.Client, "note_many", None)))

out, err = run(["gsheets", "update", "ID", "A1", '[["0.125"]]'])
check("warns on a dotted decimal (de_DE)", "WARNING" in err and "0.125" in err)
check("still writes after warning", any(c[0] == "values.update" for c in calls))

# One dot between a valid day and month matches no exempt date pattern, yet lands as a date.
_, err = run(["gsheets", "update", "ID", "A1", '[["1.5"]]'])
check("warns on a dotted day and month, naming the date it becomes",
      "'1.5'" in err and "becomes a date" in err, repr(err))

_, err = run(["gsheets", "update", "ID", "A1", '[["0.125"]]'], locale="en_US")
check("no warning on en_US", "WARNING" not in err)

_, err = run(["gsheets", "update", "ID", "A1", '[[0.125, "text"]]'])
check("no locale lookup when values are safe",
      not any(c[0] == "get" for c in calls), f"calls={[c[0] for c in calls]}")

_, err = run(["gsheets", "append", "ID", "A1", '[["1.234"]]'])
check("append is guarded too", "WARNING" in err)

# A leading '+' makes a formula in any locale, measured, so no locale read is needed.
_, err = run(["gsheets", "update", "ID", "A1", '[["+49 221", "-x", "@y"]]'], locale="en_US")
check("warns on a leading '+' whatever the locale, without reading it",
      "'+49 221'" in err and not any(c[0] == "get" for c in calls), repr(err))
check("and not on '-' or '@', which stay text", "'-x'" not in err and "'@y'" not in err, repr(err))
_, err = run(["gsheets", "update-many", "ID", '{"A1": [["+5"]]}'])
check("update-many warns on a leading '+' too", "'+5'" in err, repr(err))
_, err = run(["gsheets", "update", "ID", "A1", '[["x"]]'])
check("a reply without the echo warns of nothing", "WARNING" not in err, repr(err))


class Echo(Values):
    """Answers each write with its cells as they landed – a merge covering E1, F1 and I1."""

    def update(self, **kw):
        calls.append(("values.update", kw))
        return Exec({"updatedCells": 4, "updatedData": {
            "range": "Tab1!D1:G1", "majorDimension": "ROWS", "values": [["a"]]}},
            body=kw.get("body"))

    def append(self, **kw):
        calls.append(("values.append", kw))
        return Exec({"updates": {"updatedCells": 2, "updatedData": {
            "range": "'Tab 2'!H1:I1", "values": [["p"]]}}}, body=kw.get("body"))

    def batchUpdate(self, **kw):
        calls.append(("values.batchUpdate", kw))
        return Exec({"totalUpdatedCells": 7, "responses": [
            {"updatedData": {"range": "Tab1!A7:F7", "values": [["=A5", "", 0, False, "", "z"]]}},
            {"updatedData": {"range": "Tab1!D1:E1", "majorDimension": "COLUMNS",
                             "values": [["top"]]}}]}, body=kw.get("body"))


class EchoSheets(Sheets):
    def values(self):
        return Echo()


_, err = run(["gsheets", "update", "ID", "Tab1!D1", '[["a", "b", "c", "=x"]]'],
             sheets=EchoSheets())
check("a cell written that came back empty is named, the echo's trimmed tail included",
      "('Tab1!E1', 'Tab1!F1'" in err, repr(err))
check("a formula too, since the echo is as typed rather than evaluated",
      "'Tab1!G1')" in err, repr(err))
check("the write asks for its cells back as typed, which waits on no formula",
      calls[-1][1].get("includeValuesInResponse") is True
      and calls[-1][1].get("responseValueRenderOption") == "FORMULA", str(calls[-1][1]))
out, _ = run(["gsheets", "update", "ID", "Tab1!D1", '[["a", "b"]]'], sheets=EchoSheets())
check("and still reports the cells the API counted", "4 cells" in out, out.strip())

_, err = run(["gsheets", "append", "ID", "H1", '[["p", "q"]]'], sheets=EchoSheets())
check("append reads its echo under updates, the tab as the API names it",
      "\"'Tab 2'!I1\"" in err, repr(err))

_, err = run(["gsheets", "update-many", "ID",
              '[{"range": "Tab1!A7", "values": [["=A5", "\'", 0, false, null, "z"]]}, '
              '{"range": "Tab1!D1", "majorDimension": "COLUMNS", "values": [["top"], ["covered"]]}]'],
             sheets=EchoSheets())
check("update-many matches each reply to its range, a COLUMNS one turned",
      "1 cell(s)" in err and "'Tab1!E1'" in err, repr(err))
check("a lone apostrophe, a 0, a false and a cell left as it is by null are not flagged",
      "7'" not in err, repr(err))
check("update-many asks for the echo as typed, in its body",
      calls[-1][1]["body"].get("includeValuesInResponse") is True
      and calls[-1][1]["body"].get("responseValueRenderOption") == "FORMULA",
      str(calls[-1][1]["body"]))
# A first row left as it is echoes as an empty row, measured, so the rest stays in place.
check("a leading null row keeps the cells below it in place",
      gsheets.dropped_cells({"values": [[None], ["y"]]},
                            {"range": "Tab1!A7:A8", "values": [[], ["y"]]}) == []
      and gsheets.dropped_cells({"values": [[None], ["y"]]},
                                {"range": "Tab1!A7:A8", "values": [[]]}) == ["Tab1!A8"])
check("an echo range that names no cells is named whole, never failing a write that landed",
      gsheets.dropped_cells({"values": [["x"]]}, {"range": "Tab1!A:A"}) == ["Tab1!A:A"])

run(["gsheets", "delete-rows", "ID", "Tab1", "3", "4"])
rng = calls[-1][1]["body"]["requests"][0]["deleteDimension"]["range"]
check("delete-rows -> 0-based, end-exclusive",
      rng["startIndex"] == 2 and rng["endIndex"] == 4, str(rng))
check("delete-rows resolves the tab name", rng["sheetId"] == 7)

# reset: what a content overwrite leaves standing
out, _ = run(["gsheets", "reset", "ID", "Tab1"])
requests = calls[-1][1]["body"]["requests"]
mask = requests[0]["updateCells"]["fields"]
# Bounds read before a generator ran would miss everything below them; naming
# only the sheet means the whole grid at whatever size it is now
check("reset covers the whole current grid, not computed bounds",
      requests[0]["updateCells"]["range"] == {"sheetId": 7},
      str(requests[0]["updateCells"]["range"]))
check("reset clears each thing that survives an overwrite",
      all(f in mask for f in ("userEnteredFormat", "dataValidation", "note",
                              "textFormatRuns")), mask)
# a write under a stale merge is discarded silently, so these matter most
check("reset drops merges too", "unmergeCells" in requests[1], str(requests[1]))
# updateCells carrying no rows resets the masked fields and writes no content
check("reset keeps values", "rows" not in requests[0]["updateCells"],
      str(requests[0]["updateCells"].keys()))
check("reset leaves sizes alone by default",
      not any("updateDimensionProperties" in r for r in requests), str(len(requests)))
check("reset says what it did", "values kept" in out, out.strip())

out, _ = run(["gsheets", "reset", "--sizes", "ID", "Tab1"])
sized = [r["updateDimensionProperties"] for r in calls[-1][1]["body"]["requests"]
         if "updateDimensionProperties" in r]
check("--sizes restores rows and columns", len(sized) == 2, str(len(sized)))
check("--sizes unhides as well as resizes",
      all(d["properties"]["hiddenByUser"] is False for d in sized), str(sized))
# Sheets' own defaults, not the sheet's modal size, which a generator has moved
check("--sizes uses the API defaults, not what the sheet drifted to",
      {d["properties"]["pixelSize"] for d in sized} == {21, 100}, str(sized))
check("--sizes is announced", "sizes and hidden flags" in out, out.strip())

run(["gsheets", "reset", "ID", "Nichtda"])
check("reset refuses an unknown tab",
      isinstance(LAST_EXIT, str) and "no tab named 'Nichtda'" in LAST_EXIT, str(LAST_EXIT)[:50])

# clear and reset batch, because the quota counts calls and not ranges
out, _ = run(["gsheets", "clear", "ID", "A!A1:B2"])
check("clear always goes through batchClear", calls[-1][0] == "values.batchClear",
      calls[-1][0])

out, _ = run(["gsheets", "clear", "ID", "A!A1", "B!B2", "C!C3"])
check("clear takes several ranges in one call",
      calls[-1][1]["body"]["ranges"] == ["A!A1", "B!B2", "C!C3"], str(calls[-1][1]["body"]))
check("clear reports each range it cleared", "A!A1, B!B2, C!C3" in out, out.strip())
check("clear says it batched", "in 1 call" in out, out.strip())

out, _ = run(["gsheets", "reset", "ID", "Tab1", "Tab2"])
requests = calls[-1][1]["body"]["requests"]
check("reset covers every tab named",
      {r["updateCells"]["range"]["sheetId"] for r in requests if "updateCells" in r} == {7, 8},
      str(sorted(r["updateCells"]["range"]["sheetId"] for r in requests if "updateCells" in r)))
# one tab at a time would be two reads and two writes, for the same work
check("reset resolves every tab from one metadata read",
      len([c for c in calls if c[0] == "get"]) == 1, str([c[0] for c in calls]))
check("reset sends one write however many tabs",
      len([c for c in calls if c[0] == "batchUpdate"]) == 1, str([c[0] for c in calls]))

# the requests on their own, for a caller who already has a batchUpdate to fill
built = gsheets.reset_requests(7, 8)
check("reset_requests covers each sheet given",
      [r["updateCells"]["range"]["sheetId"] for r in built if "updateCells" in r] == [7, 8],
      str(built)[:60])
check("reset_requests is exactly what reset sends",
      built == calls[-1][1]["body"]["requests"], str(len(built)))
check("reset_requests carries sizes when asked",
      len(gsheets.reset_requests(7, sizes=True)) == 4,
      str(len(gsheets.reset_requests(7, sizes=True))))
sent.clear()
gsheets.reset_requests(7, 8, sizes=True)
check("reset_requests sends nothing itself", not sent, str(sent))

run(["gsheets", "reset", "ID", "Tab1", "Nichtda"])
check("an unknown tab fails the whole reset, naming only the unknown one",
      isinstance(LAST_EXIT, str) and "'Nichtda'" in LAST_EXIT and "Tab1" not in LAST_EXIT,
      str(LAST_EXIT)[:60])

run(["gsheets", "clear", "--sizes", "ID", "A1"])
check("--sizes is refused off `reset`",
      isinstance(LAST_EXIT, str) and "applies to `reset`" in LAST_EXIT, str(LAST_EXIT)[:50])

out, _ = run(["gsheets", "reset", "--dry-run", "ID", "Tab1"])
check("reset previews instead of sending", not any(sent) and "unmergeCells" in out,
      out.strip()[:60])

# a German date is a correct de_DE value, not a broken decimal
_, err = run(["gsheets", "update", "ID", "A1", '[["26.05.2023"],["04.10.2023"]]'])
check("German dates do not warn", "WARNING" not in err, err.strip()[:60])

# ...but a real decimal mixed in with dates still does, and is counted alone
_, err = run(["gsheets", "update", "ID", "A1",
              '[["26.05.2023"],["04.10.2023"],["0.125"]]'])
check("real decimal among dates still warns", "WARNING" in err and "'0.125'" in err)
check("dates excluded from the count", "1 value(s)" in err, err[err.find("and"):][:24])

# formulas: the other half of the same locale trap, and it points the other way
_, err = run(["gsheets", "update", "ID", "A1", '[["=IF(B7<=12,0,C7)"]]'])
check("a comma-separated formula warns", "WARNING" in err and "formula(s)" in err,
      err.strip()[:60])
check("the warning names the failure it causes", "#ERROR!" in err and ";" in err)

# a de_DE decimal INSIDE a formula is the same convention the value check
# demands – flagging it had the two halves contradict each other, 65 times
# across 7923 real formulas
for formula, flagged, why in (
        ("=0,035*B91", False, "a decimal comma"),
        ("=RUNDEN(1,5;0)", False, "a decimal inside a call"),
        ("=A1*0,5", False, "a decimal after an operator"),
        ("=IF(A1<=12,0,B1)", True, "an argument separator before a reference"),
        ("=SUM(A1, B1)", True, "a space is not a digit"),
        ("=MAX(A1,2)", True, "a reference cannot precede a decimal point"),
        ("=SUM(A1:B2,3)", True, "a range then a numeric argument"),
        ("=SUM($A$1,2)", True, "an absolute reference"),
        ("=LOG10(A1,2)", True, "a function name ending in a digit"),
        ("=MAX(12,5)", False, "undecidable, and read as a decimal on purpose"),
        # a sheet name is single-quoted, and a tab may legitimately hold a comma
        ("='Test, Komma'!A1", False, "a comma in a single-quoted sheet name"),
        ("=SUM('Plan, alt'!A1:A9)", False, "the same inside a call"),
        ("=SUM('Plan, alt'!A1,B1)", True, "a real separator after a quoted sheet name"),
        ("=CONCATENATE(\"it's\";A1,B1)", True, "an apostrophe inside a literal")):
    check(f"{why}: {formula}", gsheets.comma_separated_formula(formula) is flagged,
          formula)

_, err = run(["gsheets", "update", "ID", "A1", '[["=IF(B7<=12;0;C7)"]]'])
check("a semicolon formula is silent", "WARNING" not in err, err.strip()[:40])

# a comma inside a string literal is data, not an argument separator
_, err = run(["gsheets", "update", "ID", "A1", '[["=CONCATENATE(\"a,b\";C1)"]]'])
check("a comma inside a literal is not flagged", "WARNING" not in err, err.strip()[:60])

_, err = run(["gsheets", "update", "ID", "A1", '[["Text, mit Komma"]]'])
check("plain text with a comma is not a formula", "WARNING" not in err, err.strip()[:40])

_, err = run(["gsheets", "update", "ID", "A1", '[["=SUM(A1,B1)"],["0.125"]]'])
check("both halves warn independently", err.count("WARNING") == 2, str(err.count("WARNING")))

_, err = run(["gsheets", "update", "ID", "A1", '[["=SUM(A1,B1)"]]'], locale="en_US")
check("an en_US sheet is left alone", "WARNING" not in err, err.strip()[:40])

# one metadata read covers both checks, against a quota that counts calls
run(["gsheets", "update", "ID", "A1", '[["=SUM(A1,B1)"],["0.125"]]'])
check("both checks share one locale read",
      len([c for c in calls if c[0] == "get"]) == 1, str([c[0] for c in calls]))

# long lists are capped so the message stays readable
_, err = run(["gsheets", "update", "ID", "A1",
              '[["0.125"],["0.250"],["0.375"],["0.500"],["1.234"]]'])
check("warning caps the sample", "and 2 more" in err)

# `cells` exposes metadata that get/json cannot reach
out, _ = run(["gsheets", "cells", "ID", "C1:C2"])
data = json.loads(out)
check("cells returns CellData rows", isinstance(data, list) and data and isinstance(data[0], list))
check("cells surfaces the link", data[0][0]["hyperlink"] == "https://example.com/a")
check("cells asks for grid data", any(c[0] == "get" and c[1].get("includeGridData") for c in calls))

# several ranges must collapse into a single request – the quota counts calls
out, _ = run(["gsheets", "json", "ID", "A!A1:B2", "B!C1:D2"])
data = json.loads(out)
check("json with several ranges returns valueRanges",
      isinstance(data, list) and len(data) == 2 and data[0]["range"] == "A!A1:B2", str(data)[:60])
check("several ranges cost one batchGet",
      [c[0] for c in calls] == ["values.batchGet"], str([c[0] for c in calls]))

out, _ = run(["gsheets", "json", "ID", "A!A1:B2"])
check("one range keeps the bare value grid", json.loads(out) == [["x"], [], ["y"]], out.strip())
check("one range still uses values.get", any(c[0] == "values.get" for c in calls))

out, _ = run(["gsheets", "get", "ID", "A!A1", "B!A1"])
check("get labels each block with its range",
      "=== A!A1 ===" in out and "=== B!A1 ===" in out, repr(out[:40]))

out, _ = run(["gsheets", "get", "ID", "A!A1"])
check("one range prints bare TSV", "===" not in out, repr(out))

# update-many: every range in one write
out, _ = run(["gsheets", "update-many", "ID",
              '[{"range":"A!A1","values":[["x"]]},{"range":"B!B2","values":[["y"]]}]'])
kw = calls[-1][1]
check("update-many sends one values.batchUpdate", calls[-1][0] == "values.batchUpdate")
check("update-many keeps USER_ENTERED", kw["body"]["valueInputOption"] == "USER_ENTERED")
check("update-many carries every range", len(kw["body"]["data"]) == 2)
check("update-many says it was one request", "in 1 request" in out, out.strip())

run(["gsheets", "update-many", "ID", '{"A!A1": [["x"]], "B!B2": [["y"]]}'])
check("update-many accepts the object form",
      {d["range"] for d in calls[-1][1]["body"]["data"]} == {"A!A1", "B!B2"})

_, err = run(["gsheets", "update-many", "ID", '[{"range":"A!A1","values":[["0.125"]]}]'])
check("update-many is locale-checked too", "WARNING" in err and "0.125" in err)

# `cells` across several ranges must stay attributable, and in the order given


def block(row, col, value):
    return {"startRow": row, "startColumn": col,
            "rowData": [{"values": [{"formattedValue": value}]}]}


class TabOrder(Sheets):
    """Replies shaped as the API's were on 2026-12-11: per tab in tab order, then as given.

    `Zweiter` comes first and is hidden, `Probe` is a named range on it, and a
    tab is named `B2`.
    """
    REPLIES = {
        ("Tab1!B2", "Zweiter!A1", "Tab1!A1"): [
            ("Zweiter", 5, [block(0, 0, "Z-A1")]),
            ("Tab1", 0, [block(1, 1, "T-B2"), block(0, 0, "T-A1")])],
        ("Zweiter!B2", "Tab1!A1", "Zweiter!B2"): [
            ("Zweiter", 5, [block(1, 1, "Z-B2"), block(1, 1, "Z-B2")]),
            ("Tab1", 0, [block(0, 0, "T-A1")])],
        ("Probe", "B2", "Zweiter!A1", "'B2'"): [
            ("Zweiter", 5, [block(2, 2, "Z-C3"), block(0, 0, "Z-A1")]),
            ("Tab1", 0, [block(1, 1, "T-B2")]),
            ("B2", 9, [block(0, 0, "B2-A1")])],
        ("zweiter!A1", "PROBE", "tab1!B2"): [
            ("Zweiter", 5, [block(0, 0, "Z-A1"), block(2, 2, "Z-C3")]),
            ("Tab1", 0, [block(1, 1, "T-B2")])],
        ("'Mit ! drin'", "Tab1!A1"): [
            ("Tab1", 0, [block(0, 0, "T-A1")]),
            ("Mit ! drin", 4, [block(0, 0, "M-A1")])],
        ("Zweiter!A1", "Tab1!A1", "Tab1!B2"): [      # one block short of the ranges given
            ("Zweiter", 5, [block(0, 0, "Z-A1")]),
            ("Tab1", 0, [block(0, 0, "T-A1")])],
        ("Zweiter!A1", "Tab1!A1"): [                 # one block beyond them
            ("Zweiter", 5, [block(0, 0, "Z-A1"), block(1, 1, "Z-B2")]),
            ("Tab1", 0, [block(0, 0, "T-A1")])],
    }

    def get(self, **kw):
        calls.append(("get", kw))
        sheets = [{"properties": {"title": title, "sheetId": sid, **({"hidden": True}
                                  if title == "Zweiter" else {})}, "data": data}
                  for title, sid, data in self.REPLIES[tuple(kw["ranges"])]]
        return Exec({"sheets": sheets, "namedRanges": [{"name": "Probe", "range": {"sheetId": 5}}]})


def lined_up(*ranges):
    out, _ = run(["gsheets", "cells", "ID", *ranges], sheets=TabOrder())
    return [(b["tab"], b["rows"][0][0]["formattedValue"]) for b in json.loads(out)] if out else None


check("cells answers in the order the ranges were given, where the API answers tab by tab",
      lined_up("Tab1!B2", "Zweiter!A1", "Tab1!A1")
      == [("Tab1", "T-B2"), ("Zweiter", "Z-A1"), ("Tab1", "T-A1")])
check("and asks for what tells each range's tab",
      gsheets.LINEUP_FIELDS in calls[-1][1]["fields"]
      and "sheets.properties.title" in calls[-1][1]["fields"], calls[-1][1]["fields"])
check("a range given twice comes back twice, each in its place",
      lined_up("Zweiter!B2", "Tab1!A1", "Zweiter!B2")
      == [("Zweiter", "Z-B2"), ("Tab1", "T-A1"), ("Zweiter", "Z-B2")])
check("a named range finds its own tab, a cell-like range the first tab shown past a hidden "
      "one, and a quoted name the tab carrying it",
      lined_up("Probe", "B2", "Zweiter!A1", "'B2'")
      == [("Zweiter", "Z-C3"), ("Tab1", "T-B2"), ("Zweiter", "Z-A1"), ("B2", "B2-A1")])
check("a tab or named range matches whatever its case, as in the API, and is tagged by its title",
      lined_up("zweiter!A1", "PROBE", "tab1!B2")
      == [("Zweiter", "Z-A1"), ("Zweiter", "Z-C3"), ("Tab1", "T-B2")])
check("a quoted tab name holding a \"!\" is that whole tab",
      lined_up("'Mit ! drin'", "Tab1!A1") == [("Mit ! drin", "M-A1"), ("Tab1", "T-A1")])
check("a reply that cannot be lined up is refused rather than handed on out of order",
      lined_up("Zweiter!A1", "Tab1!A1", "Tab1!B2") is None
      and "cannot tell which block" in str(LAST_EXIT) and "--a1" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])
check("and so is one holding a block no range accounts for",
      lined_up("Zweiter!A1", "Tab1!A1") is None and "cannot tell which block" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])
run(["gsheets", "cells", "--fields=sheets.data.rowData.values(note)", "ID", "Tab1!B2",
     "Zweiter!A1", "Tab1!A1"], sheets=TabOrder())
check("a mask rooted by the caller keeps the tags and the lining up with several ranges",
      calls[-1][1]["fields"] == "sheets.data.rowData.values(note)"
      f",{gsheets.ADDRESS_FIELDS},{gsheets.LINEUP_FIELDS}", calls[-1][1]["fields"])
for bare, tab in (("B2", "Tab1"), ("C:C", "Tab1"), ("2:3", "Tab1"), ("A2:B", "Tab1"),
                  ("R2C2", "Tab1"), ("Q1", "Tab1"), ("Plan", "Plan"), ("'Q1'", "Q1"),
                  ("C", "Tab1")):
    tabs = [{"title": "Zweiter", "hidden": True}, {"title": "Tab1"}, {"title": "Q1"},
            {"title": "Plan"}]
    check(f"{bare!r} lands on {tab}", gsheets.range_tab(bare, tabs, {}) == tab,
          gsheets.range_tab(bare, tabs, {}))


class Grid(Sheets):
    """One block on a tab whose name needs quoting, with empty cells among the rest."""

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec({"sheets": [{"properties": {"title": "Kai's Plan"}, "data": [{
            "startRow": 4, "startColumn": 1,
            "rowData": [{"values": [{"note": "n"}, {}]}, {}, {"values": [{}, {"note": "m"}]}]}]}]})


out, _ = run(["gsheets", "cells", "--a1", "--fields=note", "ID", "'Kai''s Plan'!B5:C7"],
             sheets=Grid())
check("--a1 keys each cell holding something by its address, empty ones and rows left out",
      json.loads(out) == {"'Kai''s Plan'!B5": {"note": "n"}, "'Kai''s Plan'!C7": {"note": "m"}},
      out.strip())
check("and asks where the block sits, even for one range",
      gsheets.ADDRESS_FIELDS in calls[-1][1]["fields"], calls[-1][1]["fields"])
run(["gsheets", "cells", "--a1", "--fields=sheets.data.rowData.values(note)", "ID", "A1"],
    sheets=Grid())
check("a mask rooted by the caller gets the address fields added, not dropped",
      calls[-1][1]["fields"].endswith(gsheets.ADDRESS_FIELDS), calls[-1][1]["fields"])
run(["gsheets", "get", "--a1", "ID", "A1"])
check("--a1 is refused off `cells`", "applies to `cells`" in str(LAST_EXIT), str(LAST_EXIT)[:50])

out, _ = run(["gsheets", "cells", "--fields=sheets.data.rowData.values(note)", "ID", "A!A1"])
check("--fields overrides the mask",
      calls[-1][1]["fields"] == "sheets.data.rowData.values(note)", calls[-1][1]["fields"])
check("--fields is not mistaken for a range",
      calls[-1][1]["ranges"] == ["A!A1"], str(calls[-1][1]["ranges"]))

# `objects` reaches what lives beside the cells, and must make stacking visible
out, _ = run(["gsheets", "objects", "ID"])
check("objects lists every tab", "'Tab1'" in out and "'Leer'" in out, repr(out[:40]))
check("objects renders merge ranges as A1", "A1:B1" in out, out[:40])
check("objects counts identical rules as duplicates", "2 duplicate(s)" in out, out[:40])
# Row 3 is merely resized, row 5 is hidden by a collapse. Reported as one list of
# indices the line answered neither "what is odd" nor "what is not visible".
resized_line = next(l for l in out.splitlines() if "rows resized" in l)
hidden_line = next(l for l in out.splitlines() if "rows hidden" in l)
check("objects reports only deviating rows",
      resized_line.endswith("default 21px: 3"), resized_line)
check("objects keeps hidden rows apart from merely resized ones",
      hidden_line.split()[-1] == "5" and "3" not in hidden_line.split()[-1], hidden_line)
check("objects says when a tab holds nothing", "nothing beside the cells" in out, out[:40])
check("objects never asks for cell contents",
      "rowData" not in calls[-1][1]["fields"], calls[-1][1]["fields"][:40])

out, _ = run(["gsheets", "objects", "--json", "ID"])
data = json.loads(out)
check("objects --json keeps the structures",
      data["Tab1"]["protectedRanges"][0]["protectedRangeId"] == 7)
check("objects --json summarises dimensions",
      data["Tab1"]["rows"]["defaultPixelSize"] == 21
      and [e["index"] for e in data["Tab1"]["rows"]["exceptions"]] == [3, 5],
      str(data["Tab1"].get("rows")))
check("objects omits empty collections", "charts" not in data["Tab1"], str(data["Tab1"].keys()))
check("objects keeps an empty tab in the output", data["Leer"] == {"sheetId": 1})

out, _ = run(["gsheets", "objects", "ID", "Tab1"])
check("objects filters by tab", "'Tab1'" in out and "'Leer'" not in out, repr(out[:40]))

run(["gsheets", "objects", "ID", "Nichtda"])
check("objects rejects an unknown tab",
      isinstance(LAST_EXIT, str) and "no tab named Nichtda" in LAST_EXIT, str(LAST_EXIT)[:50])

# --duplicates: the diagnosis turned into the fix, and the order it needs
out, err = run(["gsheets", "objects", "--duplicates", "ID"])
requests = json.loads(out)
rules = [r["deleteConditionalFormatRule"] for r in requests if "deleteConditionalFormatRule" in r]
check("--duplicates emits a delete per redundant copy", len(requests) == 3, str(requests))
# Front to back these would delete a B and then C: the wrong rules, silently
check("conditional formats are deleted highest index first",
      [r["index"] for r in rules] == [3, 1], str(rules))
check("each names the sheet its indices belong to", all(r["sheetId"] == 0 for r in rules))
check("an id-based duplicate is deleted by id, not position",
      {"deleteProtectedRange": {"protectedRangeId": 8}} in requests, str(requests))
check("the first copy is the one kept",
      not any(r.get("deleteProtectedRange", {}).get("protectedRangeId") == 7
              for r in requests))
check("a lone object is left alone",
      not any("deleteBanding" in r for r in requests), str(requests))
# The summary mask would call two charts sharing a title the same chart
check("--duplicates compares whole objects, not the summary's mask",
      "spec.title" not in calls[-1][1]["fields"] and "sheets.charts," in calls[-1][1]["fields"],
      calls[-1][1]["fields"][:60])
check("comparing whole objects still costs one call",
      len([c for c in calls if c[0] == "get"]) == 1 and not calls[-1][1]["includeGridData"],
      str(len(calls)))
check("--duplicates sends nothing", not any(sent[-1:]), str(sent[-1:]))
check("the note says how to apply it, on stderr",
      "gsheets batch ID" in err and "Nothing was sent" in err, err.strip()[:60])
check("a duplicate no delete expresses is reported, not silently dropped",
      "of 4 found" in err, err.strip()[:80])

out, _ = run(["gsheets", "objects", "--duplicates", "ID", "Leer"])
check("a clean tab emits an empty batch", json.loads(out) == [], out.strip())

run(["gsheets", "objects", "--duplicates", "--json", "ID"])
check("--duplicates and --json are refused together",
      isinstance(LAST_EXIT, str) and "pick one" in LAST_EXIT, str(LAST_EXIT)[:50])

run(["gsheets", "get", "--duplicates", "ID"])
check("--duplicates is refused off `objects`",
      isinstance(LAST_EXIT, str) and "applies to `objects`" in LAST_EXIT, str(LAST_EXIT)[:50])

check("a1 renders a bounded range",
      gsheets.a1({"startRowIndex": 0, "endRowIndex": 1,
                  "startColumnIndex": 0, "endColumnIndex": 2}) == "A1:B1")
check("a1 names a range with no bounds", gsheets.a1({}) == "whole sheet")
check("column letters go past Z", gsheets.col_name(26) == "AA", gsheets.col_name(26))

# a hand-typed argument is normal input, so a bad one must not raise
run(["gsheets", "batch", "ID", "{oops"])
check("malformed JSON is one line",
      isinstance(LAST_EXIT, str) and "invalid JSON" in LAST_EXIT, str(LAST_EXIT)[:60])
run(["gsheets", "delete-rows", "ID", "Tab1", "x", "4"])
check("a non-numeric row is one line",
      isinstance(LAST_EXIT, str) and "whole number" in LAST_EXIT, str(LAST_EXIT)[:60])

# a swallowed flag is the worst failure here: the write goes through silently
run(["gsheets", "update", "--dryrun", "ID", "A1", '[["x"]]'])
check("a mistyped --dry-run is refused",
      isinstance(LAST_EXIT, str) and "unknown option: --dryrun" in LAST_EXIT,
      str(LAST_EXIT)[:50])
check("and nothing was written", not any(sent), str(sent))

run(["gsheets", "cells", "--fields=", "ID", "A1"])
check("an empty --fields= is refused rather than defaulted",
      isinstance(LAST_EXIT, str) and "is empty" in LAST_EXIT, str(LAST_EXIT)[:40])

run(["gsheets", "json", "--json", "ID", "A1"])
check("--json is refused where it would do nothing",
      isinstance(LAST_EXIT, str) and "applies to `objects`" in LAST_EXIT, str(LAST_EXIT)[:50])

for payload in ('[["Tab!A1", [[1]]]]', '"text"', '[{"values":[[1]]}]'):
    run(["gsheets", "update-many", "ID", payload])
    check(f"update-many refuses {payload[:18]}",
          isinstance(LAST_EXIT, str) and "expected" in LAST_EXIT, str(LAST_EXIT)[:40])
    check("update-many sent nothing when refused", not any(sent), str(sent))

out, _ = run(["gsheets", "update-many", "--dry-run", "ID",
              '[{"range":"A!A1","values":[["x"]]}]'])
check("update-many honours --dry-run",
      json.loads(out)["body"]["data"][0]["range"] == "A!A1" and not any(sent), out[:60])

# --dry-run must show the real request and send nothing
out, _ = run(["gsheets", "update", "--dry-run", "ID", "A1", '[["x"]]'])
shown = json.loads(out)
check("dry-run prints the request it would send",
      shown["dry-run"] is True and shown["body"] == {"values": [["x"]]}, out[:60])
check("dry-run sends no write", not any(sent), str(sent))

# reads still happen, which is what makes the preview trustworthy
_, err = run(["gsheets", "update", "--dry-run", "ID", "A1", '[["0.125"]]'])
check("dry-run still reads, so the locale check fires", "WARNING" in err, err[:40])
check("dry-run wrote nothing even after reading", not any(sent), str(sent))

out, _ = run(["gsheets", "create", "--dry-run", "Neu"])
check("dry-run create leaves no spreadsheet behind",
      json.loads(out)["body"] == {"properties": {"title": "Neu"}} and not any(sent), out[:60])
check("dry-run create prints no URL", "FAKEID" not in out, out[:40])

out, _ = run(["gsheets", "delete-rows", "--dry-run", "ID", "Tab1", "3", "4"])
check("dry-run covers structural writes too",
      json.loads(out)["body"]["requests"][0]["deleteDimension"]["range"]["startIndex"] == 2
      and not any(sent), out[:60])

out, _ = run(["gsheets", "update", "ID", "A1", '[["x"]]'])
check("without --dry-run the write really goes", any(sent), str(sent))
check("and the normal success line comes back", "update: 2 cells" in out, out.strip())

# `link` must write text + run and leave userEnteredFormat alone
run(["gsheets", "link", "ID", "'Tab1'!B2",
     '[["Label","https://example.com/x"],["Zwei","https://example.com/y"]]'])
req = calls[-1][1]["body"]["requests"][0]["updateCells"]
check("link starts at the parsed cell",
      req["start"] == {"sheetId": 7, "rowIndex": 1, "columnIndex": 1}, str(req["start"]))
check("link writes one cell per pair", len(req["rows"]) == 2)
check("link sets a whole-cell run",
      req["rows"][0]["values"][0]["textFormatRuns"][0]["format"]["link"]["uri"]
      == "https://example.com/x")
check("link touches only value and runs", req["fields"] == "userEnteredValue,textFormatRuns")

# an empty URL clears the run rather than writing a bogus link
run(["gsheets", "link", "ID", "A1", '[["Nur Text",""]]'])
req = calls[-1][1]["body"]["requests"][0]["updateCells"]
check("link with no URL clears the run", req["rows"][0]["values"][0]["textFormatRuns"] == [])
check("and reads which tabs are hidden, which a range naming no tab depends on",
      "hidden" in calls[0][1]["fields"], calls[0][1]["fields"])

run(["gsheets", "link", "ID", "Tab1!A:A", '[["a", "b"]]'])
check("link refuses a range it cannot read before reading the sheet, quoting it whole",
      isinstance(LAST_EXIT, str) and "'Tab1!A:A'" in LAST_EXIT and not calls,
      f"{str(LAST_EXIT)[:50]} {calls[:1]}")
run(["gsheets", "link", "ID", "Tab1!A1", "[5]"])
check("link refuses pairs that are not lists in one line, not a traceback",
      isinstance(LAST_EXIT, str) and LAST_EXIT.startswith("link: expected"), str(LAST_EXIT)[:50])


class Merged(Sheets):
    """Tab1 with D1:D2 merged down and F1:G1 across."""

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec({"sheets": [{"properties": {"title": "Tab1", "sheetId": 7}, "merges": [
            {"sheetId": 7, "startRowIndex": 0, "endRowIndex": 2,
             "startColumnIndex": 3, "endColumnIndex": 4},
            {"sheetId": 7, "startRowIndex": 0, "endRowIndex": 1,
             "startColumnIndex": 5, "endColumnIndex": 7}]}]})


_, err = run(["gsheets", "link", "ID", "Tab1!D1",
              '[["a", "https://example.com/1"], ["b", ""], ["c", "https://example.com/3"]]'],
             sheets=Merged())
check("link warns on each cell a merge covers, though its range holds the merge's top-left",
      "1 cell(s)" in err and "'Tab1!D2'" in err, repr(err))
check("and still writes, the merge read in the one call it makes for the tab",
      [c[0] for c in calls] == ["get", "batchUpdate"], str([c[0] for c in calls]))
_, err = run(["gsheets", "link", "ID", "Tab1!G1", '[["x", "https://example.com/x"]]'],
             sheets=Merged())
check("a merge across counts too", "'Tab1!G1'" in err, repr(err))
_, err = run(["gsheets", "link", "ID", "Tab1!D1", '[["a", "https://example.com/1"], ["", ""]]'],
             sheets=Merged())
check("an empty pair on a covered cell loses nothing, so no warning", "WARNING" not in err,
      repr(err))

# two short dot-separated groups are a date to Sheets ("1.2.3" -> 01.02.2003),
# so warning about them would be noise just like a full date
_, err = run(["gsheets", "update", "ID", "A1", '[["1.2.3"],["9.9.9"],["31.12.99"]]'])
check("short dates do not warn", "WARNING" not in err, err.strip()[:60])

# ...while the shapes that really do mangle are still caught
_, err = run(["gsheets", "update", "ID", "A1", '[["1.234.567"],["0.125"]]'])
check("three-digit groups still warn", "WARNING" in err and "2 value(s)" in err)

# missing arguments must explain themselves, not raise IndexError
for cmd, need in (("cells", 1), ("link", 2), ("update", 2), ("clear", 1),
                  ("delete-rows", 3), ("batch", 1), ("update-many", 1), ("reset", 1),
                  ("insert-rows", 2), ("group-rows", 3), ("ungroup-rows", 3)):
    run(["gsheets", cmd, "ID"])
    check(f"{cmd} reports missing arguments",
          isinstance(LAST_EXIT, str) and f"expected {need} argument" in LAST_EXIT,
          str(LAST_EXIT)[:50])

# an API error must stay one readable line: Google answers some requests with a
# full HTML page, and a raw traceback would dump kilobytes into the caller's output
class Resp:
    status = 403
    reason = "Forbidden"


class Failing(Sheets):
    def __init__(self, err):
        super().__init__()
        self.err = err

    def get(self, **kw):
        raise self.err


def run_failing(argv, err):
    global LAST_EXIT
    LAST_EXIT = None
    gsheets.api = lambda: Failing(err)
    out, errout = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errout):
        try:
            gsheets.main()
        except SystemExit as e:
            LAST_EXIT = e.code
    return out.getvalue(), errout.getvalue()


run_failing(["gsheets", "info", "ID"],
            HttpError(Resp(), b'{"error": {"message": "Sheets API has not been used"}}'))
check("an API error exits with one line",
      isinstance(LAST_EXIT, str) and LAST_EXIT == "HTTP 403: Sheets API has not been used",
      str(LAST_EXIT)[:70])

run_failing(["gsheets", "info", "ID"], HttpError(Resp(), b"<!DOCTYPE html><html>" + b"x" * 5000))
check("an HTML error page is summarised, not printed",
      isinstance(LAST_EXIT, str) and len(LAST_EXIT) < 200 and "HTML error page" in LAST_EXIT,
      f"{len(str(LAST_EXIT))} chars")

DEAD = ("no connection to sheets.googleapis.com over IPv6 or IPv4 within 10s – "
        "is the network down?")
run_failing(["gsheets", "info", "ID"], gauth.Unreachable(gauth.errno.EHOSTUNREACH, DEAD))
check("a dead network exits with one line, not a traceback", LAST_EXIT == DEAD, str(LAST_EXIT))

OFFLINE = "cannot resolve sheets.googleapis.com – is the network down?"
try:
    try:
        raise gauth.Unresolvable(gauth.socket.EAI_NONAME, OFFLINE)
    except OSError:
        raise httplib2.ServerNotFoundError("Unable to find the server at sheets.googleapis.com")
except httplib2.ServerNotFoundError as err:
    wrapped = err
run_failing(["gsheets", "info", "ID"], wrapped)
check("offline too, dug out from under httplib2's wrapping", LAST_EXIT == OFFLINE, str(LAST_EXIT))
try:
    run_failing(["gsheets", "info", "ID"], RuntimeError("a bug"))
    escaped = False
except RuntimeError:
    escaped = True
check("while any other error still surfaces whole, traceback and all", escaped)

# a transient 503 must not become a write that silently never happened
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
_real_build, _real_creds = gsheets.build, gsheets.credentials
gsheets.build = lambda *a, **kw: (_built.update(kw)
                                 or type("S", (), {"spreadsheets": lambda s: "svc",
                                                   "documents": lambda s: "svc"})())
gsheets.credentials = lambda: "creds"
REAL_API()
gsheets.build, gsheets.credentials = _real_build, _real_creds
check("api() hands out a retrying service",
      _built.get("requestBuilder") is gauth.RetryingRequest, str(_built.get("requestBuilder")))

run(["gsheets", "update-many", "ID", '[{"range":"A!A1","values":[["x"]]}]'])
check("writes ask the library to retry",
      retries and all(r == gauth.RETRIES for r in retries), str(retries))
check("the retry count is more than zero", gauth.RETRIES > 0, str(gauth.RETRIES))

# an unattested address must say so, so `create` cannot give false reassurance
use_token(email="tester@example.com", source="inferred")
out, _ = run(["gsheets", "whoami"])
check("inferred account is labelled", "inferred" in out, out.splitlines()[0])

os.unlink(token_path)
if os.path.exists(gauth.TOKEN):
    os.unlink(gauth.TOKEN)

# The library is the point of the class: a guard that exits takes the caller's
# run down with it, and driving main() would never catch that.
def direct(fn):
    try:
        return "ok", fn()
    except gauth.ToolError as e:
        return "ToolError", str(e)
    except SystemExit as e:
        return "SystemExit", str(e.code)


print("\n--- Client, called directly ---")
use_token()
client = gsheets.Client("ID", service=Sheets())

for name, call in (
        ("update_many with a bad shape", lambda: client.update_many([["A1", [[1]]]])),
        ("cells with no range at all", lambda: client.cells()),
        ("link with an unparseable range", lambda: client.link("not-a-range", [["a", "b"]])),
        ("delete_rows on an unknown tab", lambda: client.delete_rows("Nichtda", 1, 2)),
        ("objects on an unknown tab", lambda: client.objects("Nichtda"))):
    kind, msg = direct(call)
    check(f"{name} raises instead of exiting", kind == "ToolError", f"{kind}: {str(msg)[:40]}")

check("Client(service=…) uses the service it was given", client.service is not None)
check("and hands it back from api(), the guess an agent makes first",
      client.api() is client.service)
check("update_many returns a plain cell count",
      isinstance(client.update_many({"A!A1": [[1]]}), int))
check("read always returns range-tagged blocks",
      all("range" in b for b in client.read("A!A1", "B!B1")))
check("rows returns just the grid", client.rows("A!A1") == [["x"], [], ["y"]])
check("objects returns a dict keyed by tab", set(client.objects()) == {"Tab1", "Leer"})


class Quoted(Sheets):
    """Tab names holding a quote, which an A1 reference doubles – as `comments` prints them."""

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec({"sheets": [{"properties": {"title": "Kai's Plan", "sheetId": 5}},
                                {"properties": {"title": "'Zitat'", "sheetId": 6}}]})


quoted = gsheets.Client("ID", service=Quoted())
for rng, start in ((gsheets.quoted_tab("Kai's Plan") + "!B2",
                    {"sheetId": 5, "rowIndex": 1, "columnIndex": 1}),
                   (gsheets.quoted_tab("'Zitat'") + "!C3:C",
                    {"sheetId": 6, "rowIndex": 2, "columnIndex": 2})):
    kind, _ = direct(lambda rng=rng: quoted.link(rng, [["a", "https://example.com/q"]]))
    got = calls[-1][1].get("body", {}).get("requests", [{}])[0].get("updateCells", {}).get("start")
    check(f"link finds the tab in {rng}, its doubled quotes undone", kind == "ok" and got == start,
          f"{kind}: {got}")
check("quoted_tab doubles a quote inside a tab name",
      gsheets.quoted_tab("Kai's Plan") == "'Kai''s Plan'", gsheets.quoted_tab("Kai's Plan"))
calls.clear()
quoted.read()
check("reading a first tab named with a quote asks for it quoted, the quote doubled",
      calls[-1][1].get("range") == "'Kai''s Plan'", str(calls[-1][1].get("range")))

# --- row numbers, dimension groups and rooted field masks ---------------------
# All three came from an agent driving the tool from another machine. Two of them
# the fixture above actively hid.

check("start_row reads an offset range", gsheets.start_row("Tab!A5:C9") == 5)
check("start_row handles a bare tab's resolved echo",
      gsheets.start_row("Tab!A1:Z997") == 1)
check("start_row survives a tab name holding a bang",
      gsheets.start_row("'Te!st'!A12:B20") == 12)
check("start_row falls back to 1 with no row in the range",
      gsheets.start_row("Tab!A:C") == 1)

check("dim_a1 spans rows 1-based inclusive",
      gsheets.dim_a1({"dimension": "ROWS", "startIndex": 4, "endIndex": 8}) == "5:8")
check("dim_a1 spans columns as letters",
      gsheets.dim_a1({"dimension": "COLUMNS", "startIndex": 4, "endIndex": 8}) == "E:H")
check("dim_a1 with no bounds is honestly the whole sheet",
      gsheets.dim_a1({"dimension": "ROWS"}) == "whole sheet")
check("ranges_of gives a group its real span, not 'whole sheet'",
      gsheets.ranges_of({"range": {"dimension": "ROWS", "startIndex": 20,
                                   "endIndex": 23}, "depth": 1}) == ["21:23"])
check("ranges_of surfaces the collapse state",
      gsheets.ranges_of({"range": {"dimension": "ROWS", "startIndex": 20,
                                   "endIndex": 23}, "depth": 1,
                         "collapsed": True}) == ["21:23 collapsed"])
check("a GridRange is still read as one",
      gsheets.ranges_of({"range": PROTECT["range"]}) == ["C1:D5"])

out, _ = run(["gsheets", "objects", "SHEET", "Tab1"])
check("the objects summary names the group's rows",
      "1:4" in out and "whole sheet" not in out, out)

check("a bare CellData path is rooted for spreadsheets.get",
      gsheets.root_cell_mask("hyperlink") ==
      "sheets.data.rowData.values(hyperlink),sheets.properties.title,"
      "sheets.data(startRow,startColumn)")
check("an already-rooted mask is passed through untouched",
      gsheets.root_cell_mask("sheets.data.rowData.values.hyperlink") ==
      "sheets.data.rowData.values.hyperlink")
run(["gsheets", "cells", "SHEET", "Tab1!C5", "--fields=hyperlink"])
mask = next(kw["fields"] for name, kw in calls if name == "get")
check("cells --fields=hyperlink reaches the API rooted", 
      mask.startswith("sheets.data.rowData.values(hyperlink)"), mask)
check("the rooted mask keeps the multi-range block tags",
      "sheets.properties.title" in mask and "startRow" in mask, mask)

out, _ = run(["gsheets", "get", "SHEET", "Tab1!A5:C9", "--row-numbers"])
check("get --row-numbers anchors on the API's range, not on line 1",
      out.splitlines() == ["5\tx", "6\t", "7\ty"], str(out.splitlines()))
out, _ = run(["gsheets", "get", "SHEET", "Tab1!A5:C9"])
check("get without the flag is byte-for-byte as before",
      out.splitlines() == ["x", "", "y"], str(out.splitlines()))
out, _ = run(["gsheets", "json", "SHEET", "Tab1!A5:C9", "--row-numbers"])
check("json --row-numbers tags each row",
      json.loads(out)[0] == {"row": 5, "values": ["x"]}, out[:70])
check("json --row-numbers keeps a blank row addressable",
      json.loads(out)[1] == {"row": 6, "values": []}, out[:70])

# --- insert-rows, group-rows, ungroup-rows ------------------------------------
# 1-based inclusive at this surface, like delete-rows, against the API's 0-based
# end-exclusive insertDimension. The descending order is the reason these exist.

out, _ = run(["gsheets", "insert-rows", "ID", "Tab1", "5", "12", "20"])
spans = [r["insertDimension"]["range"] for r in calls[-1][1]["body"]["requests"]]
check("insert-rows sends one request per position, in ONE call",
      len(spans) == 3 and sum(1 for c in calls if c[0] == "batchUpdate") == 1,
      str(len(spans)))
# Front to back, the 12 and the 20 would both land a row too low
check("insert-rows orders the positions highest first",
      [s["startIndex"] for s in spans] == [20, 12, 5],
      str([s["startIndex"] for s in spans]))
check("'after row N' is index N, one row by default",
      spans[-1] == {"sheetId": 7, "dimension": "ROWS", "startIndex": 5, "endIndex": 6},
      str(spans[-1]))
check("insert-rows says what it did against the ORIGINAL grid",
      "after row 5, 12, 20" in out, out.strip())

run(["gsheets", "insert-rows", "ID", "Tab1", "5", "--count=3"])
span = calls[-1][1]["body"]["requests"][0]["insertDimension"]["range"]
check("--count sets the height of each insert",
      (span["startIndex"], span["endIndex"]) == (5, 8), str(span))

run(["gsheets", "insert-rows", "ID", "Tab1", "5", "5", "9"])
check("two inserts after the same row collapse into one",
      len(calls[-1][1]["body"]["requests"]) == 2,
      str(len(calls[-1][1]["body"]["requests"])))

sent.clear()
out, _ = run(["gsheets", "insert-rows", "--dry-run", "ID", "Tab1", "5"])
check("insert-rows honours --dry-run", not any(sent), str(sent))

run(["gsheets", "group-rows", "ID", "Tab1", "5", "8"])
rng = calls[-1][1]["body"]["requests"][0]["addDimensionGroup"]["range"]
check("group-rows takes a 1-based inclusive span",
      (rng["startIndex"], rng["endIndex"]) == (4, 8), str(rng))
run(["gsheets", "ungroup-rows", "ID", "Tab1", "5", "8"])
rng = calls[-1][1]["body"]["requests"][0]["deleteDimensionGroup"]["range"]
check("ungroup-rows takes the same span",
      (rng["startIndex"], rng["endIndex"]) == (4, 8), str(rng))
check("group-rows reports the rows it grouped",
      "grouped rows 5-8" in run(["gsheets", "group-rows", "ID", "Tab1", "5", "8"])[0])

for name, call in (
        ("insert-rows with no position", lambda: client.insert_rows("Tab1")),
        ("insert-rows with a zero count",
         lambda: client.insert_rows("Tab1", 5, count=0)),
        ("insert-rows given a 0-based row", lambda: client.insert_rows("Tab1", 0)),
        ("group-rows given a backwards span",
         lambda: client.group_rows("Tab1", 8, 5)),
        ("group-rows given row 0", lambda: client.group_rows("Tab1", 0, 5))):
    kind, msg = direct(call)
    check(f"{name} raises instead of exiting", kind == "ToolError",
          f"{kind}: {str(msg)[:52]}")

# A flag that applies nowhere is refused, not swallowed – the rule the older options
# already follow. Ignoring --row-numbers on a write tells the caller an option took
# effect when it did not, which is the same failure --dry-run is protected from.
for argv, why in (
        (["gsheets", "update", "ID", "A1", '[["x"]]', "--row-numbers"], "--row-numbers"),
        (["gsheets", "get", "ID", "A!A1", "--count=9"], "--count="),
        (["gsheets", "get", "ID", "A!A1", "--fields=hyperlink"], "--fields=")):
    run(argv)
    check(f"{why} is refused where it does nothing",
          isinstance(LAST_EXIT, str) and why in LAST_EXIT, str(LAST_EXIT)[:60])

run(["gsheets", "json", "ID", "A!A1", "--row-numbers"])
check("--row-numbers still works where it belongs", LAST_EXIT is None, str(LAST_EXIT)[:60])
run(["gsheets", "cells", "ID", "A!A1", "--fields=hyperlink"])
check("--fields still works on cells", LAST_EXIT is None, str(LAST_EXIT)[:60])
run(["gsheets", "insert-rows", "ID", "Tab1", "5", "--count=2"])
check("--count still works on insert-rows", LAST_EXIT is None, str(LAST_EXIT)[:60])

# --- comments -------------------------------------------------------------------
# The fixtures are shaped like the measured reads – place_comments() lists the cases.
print("\n--- comments ---")


def post(created, text="", **extra):
    return {"content": text, "createTime": created, "updateTime": created,
            "author": {"displayName": extra.pop("author", "Alex")}, **extra}


def anchor_id(cid):
    return f'{{"type":"workbook-range","uid":0,"range":"{cid}"}}'


def thread(cid, created, text, anchored=True, quoted=None, status="OPEN", replies=()):
    return {"commentId": cid, "status": status, "headPost": post(created, text),
            "replies": list(replies),
            **({"anchorId": anchor_id(cid)} if anchored else {}),
            **({"plainTextQuote": quoted} if quoted is not None else {})}


def anchor(cid, **rng):
    return {"anchorId": anchor_id(cid), "range": rng}


def cell(row, col, rows=1, cols=1):
    return {"startRowIndex": row, "endRowIndex": row + rows,
            "startColumnIndex": col, "endColumnIndex": col + cols}


COMMENTS = [
    thread("open", "2026-09-07T14:33:34.800Z", "Versicherungen? & <b>", quoted="&#216; Honorar"),
    thread("orphan", "2026-09-07T14:35:00.100Z", "Zeile weg", quoted="2: comment B5"),
    thread("colgone", "2026-09-07T14:35:30.000Z", "Spalte weg"),
    thread("done", "2026-09-07T14:37:00.000Z", "Zu hoch", status="RESOLVED", replies=[
        {"postId": "r1", **post("2026-09-08T09:00:00.000Z", "Stimmt", author="Kai")},
        {"postId": "r2", **post("2026-09-08T09:01:00.000Z", commentAction="RESOLVE",
                                author="Kai")},
        {"postId": "r3", **post("2026-09-08T09:02:00.000Z", deleted=True)}]),
    thread("realA1", "2026-09-07T14:38:00.000Z", "Kopfzeile"),
    thread("file", "2026-09-07T14:39:00.000Z", "Ohne Zelle", anchored=False),
    thread("tabgone", "2026-09-07T14:40:00.000Z", "Blatt weg", quoted="Alt"),
    thread("twin", "2026-09-07T14:41:00.100Z", "Checken"),
    thread("wide", "2026-09-07T14:42:00.000Z", "Breit"),
]
COMMENT_SHEET = {"comments": COMMENTS, "sheets": [
    {"properties": {"title": "Annahmen"}, "commentAnchors": [
        anchor("open", **cell(6, 1)),
        anchor("orphan", startRowIndex=4, endRowIndex=4, startColumnIndex=2, endColumnIndex=3),
        anchor("colgone", startRowIndex=9, endRowIndex=10, startColumnIndex=3, endColumnIndex=3),
        anchor("done", **cell(40, 3)),
        # Measured with its zeros present – one left out reads as 0 all the same.
        anchor("realA1", endRowIndex=1, endColumnIndex=1)]},
    {"properties": {"title": "Personal: Plan"}, "commentAnchors": [
        anchor("twin", **cell(39, 1)), anchor("wide", **cell(39, 1, rows=2, cols=2))]},
]}
MADE = {"commentId": "new", "status": "OPEN", "plainTextQuote": "Anker",
        "headPost": post("2026-09-15T08:00:00.000Z", "Bitte prüfen")}


class Threaded(Sheets):
    """The Sheets API with threads: reads keep their request, writes answer like Google's."""

    def __init__(self, merges=()):
        super().__init__()
        self.reads, self.merges = [], list(merges)

    def get(self, **kw):
        fields = kw.get("fields") or ""
        if "comments(" in fields:
            calls.append(("get", kw))
            request = Exec(COMMENT_SHEET)
            self.reads.append(request)
            return request
        if "merges" in fields:
            calls.append(("get", kw))
            return Exec({"sheets": [
                {"properties": {"title": "Tab1", "sheetId": 7}, "merges": self.merges},
                {"properties": {"title": "Tab2", "sheetId": 8}}]})
        return super().get(**kw)

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        kinds = [next(iter(r)) for r in kw["body"]["requests"]]
        replies = [{"insertComment": {"commentThread": MADE}} if k == "insertComment" else
                   {"addCommentReply": {"post": {"postId": "p1"}}} for k in kinds]
        return Exec({"replies": replies}, body=kw.get("body"))


def crun(argv, sheets=None):
    return run(argv, sheets=sheets or Threaded())


threaded = Threaded()
out, err = crun(["gsheets", "comments", "--json", "--all", "ID"], threaded)
listed = json.loads(out)
placed = {c["id"]: c for c in listed}


def where(cid):
    return placed[cid]["placement"], placed[cid]["tab"], placed[cid]["cell"]


check("an open thread lands on its tab and cell", where("open") == ("cell", "Annahmen", "B7"),
      str(where("open")))
check("a thread whose row was deleted is reported as such, on its tab and on no cell",
      where("orphan") == ("deleted", "Annahmen", None), str(where("orphan")))
check("so is one whose column was deleted", where("colgone") == ("deleted", "Annahmen", None),
      str(where("colgone")))
check("a thread whose tab was deleted is reported on no tab at all",
      where("tabgone") == ("deleted", None, None), str(where("tabgone")))
check("a thread on A1 is a cell like any other, its zero indices missing or not",
      where("realA1") == ("cell", "Annahmen", "A1"), str(where("realA1")))
check("a resolved thread keeps its cell",
      where("done") == ("cell", "Annahmen", "D41") and placed["done"]["resolved"] is True,
      str(where("done")))
check("an anchor spanning more than one cell is named as the range",
      where("wide") == ("cell", "Personal: Plan", "B40:C41"), str(where("wide")))
check("a comment without an anchor claims no cell", where("file") == ("none", None, None))
check("the text the cell held is unescaped, the post itself left as written",
      placed["open"]["quoted"] == "Ø Honorar" and placed["open"]["text"] == "Versicherungen? & <b>",
      f"{placed['open']['quoted']!r} {placed['open']['text']!r}")
check("resolved reads as false on an open thread", placed["open"]["resolved"] is False)
check("a deleted reply is dropped, the action reply kept as an action",
      [(r["id"], r["action"]) for r in placed["done"]["replies"]]
      == [("r1", None), ("r2", "resolve")], str(placed["done"]["replies"]))
check("threads are listed newest first", [c["id"] for c in listed][:2] == ["wide", "twin"],
      str([c["id"] for c in listed][:3]))
check("a listing is one read and writes nothing",
      [name for name, _ in calls] == ["get"] and not any(sent), str([n for n, _ in calls]))
check("the read asks for the threads and every tab's anchors by name",
      gcomments.THREAD_FIELDS in calls[0][1]["fields"]
      and "commentAnchors" in calls[0][1]["fields"], calls[0][1]["fields"])
check("and for the threads by a parameter the old client library does not know",
      threaded.reads[0].uri.endswith("commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED"),
      threaded.reads[0].uri)
# A request the installed library builds from its bundled description, offline, carries a
# query string already – the case the fake's bare URI never reaches.
from googleapiclient.discovery import build as offline_build  # noqa: E402
offline = offline_build("sheets", "v4", developerKey="offline", static_discovery=True)
uri = gcomments.including_comments(offline.spreadsheets().get(spreadsheetId="S",
                                                              fields="comments")).uri
check("on a request the library built, the parameter joins the query string it has",
      uri.count("?") == 1 and uri.endswith("&commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED")
      and "fields=comments" in uri, uri)

out, err = crun(["gsheets", "comments", "ID"])
check("the text listing leaves resolved threads out by default",
      "id=done" not in out and "id=open" in out, repr(out[:60]))
check("and says how many it left out, on stderr",
      "1 resolved thread(s) not shown – --all includes them" in err, err.strip())
check("a tab name that needs quoting is quoted, so the reference can be reused",
      "'Personal: Plan'!B40" in out, out[out.find("Personal") - 1:][:24])
check("an orphan says its cell was deleted, and what the cell read",
      "Annahmen (its cell was deleted)  open  id=orphan" in out and "'2: comment B5'" in out,
      out[out.find("id=orphan") - 36:][:60])
check("a thread on a deleted tab says so", "(its tab was deleted)  open  id=tabgone" in out,
      out[out.find("id=tabgone") - 30:][:50])
out, _ = crun(["gsheets", "comments", "--all", "ID"])
check("--all prints resolved threads, their replies and the status change",
      "Annahmen!D41  resolved  id=done" in out and "Kai" in out and "(marked resolved)" in out,
      out[out.find("id=done") - 20:][:60])
kind, got = direct(lambda: gsheets.Client("ID", service=Threaded()).comments())
check("Client.comments() returns the placed threads in-process",
      kind == "ok" and {c["id"]: c["cell"] for c in got}["open"] == "B7", f"{kind}")

# Writing: a thread of its own, a reply and resolving or reopening as a reply with the action.
out, _ = crun(["gsheets", "comment", "ID", "Tab2!B2", "Bitte", "prüfen"])
check("comment starts a thread on the cell named, words joined, after one read of the tabs",
      [name for name, _ in calls] == ["get", "batchUpdate"]
      and calls[-1][1]["body"]["requests"] == [{"insertComment": {"content": "Bitte prüfen",
          "coordinate": {"sheetId": 8, "rowIndex": 1, "columnIndex": 1}}}],
      str(calls[-1][1].get("body")))
check("and says what it did, with what the cell reads",
      out.strip() == "commented on Tab2!B2  id=new  (the cell reads 'Anker')", out.strip())
MERGE = {"sheetId": 7, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 4,
         "endColumnIndex": 6}
for argv, why in ((["gsheets", "comment", "ID", "Tab1!B2:C3", "x"], "is a range"),
                  (["gsheets", "comment", "ID", "Tab1!F2", "x"], "covered by the merge E2:F2"),
                  (["gsheets", "comment", "ID", "Nope!A1", "x"], "no tab named 'Nope'"),
                  (["gsheets", "comment", "ID", "Tab1!B2", " "], "the text is empty"),
                  (["gsheets", "comment", "ID", "Tab1!A:A", "x"], "cannot read a cell range"),
                  (["gsheets", "comment", "ID", "Tab1!B2"], "expected 2 argument")):
    crun(argv, Threaded(merges=[MERGE]))
    check(f"comment {argv[3]} is refused, nothing sent: {why}",
          isinstance(LAST_EXIT, str) and why in LAST_EXIT and not any(sent), str(LAST_EXIT)[:60])
crun(["gsheets", "comment", "ID", "Tab1!B2:C3", "x"], Threaded())
check("a range is refused before any call, as an unreadable cell is", not calls, str(calls)[:60])
crun(["gsheets", "comment", "ID", "Tab1!E2", "x"], Threaded(merges=[MERGE]))
check("a merge's top-left takes a thread",
      LAST_EXIT is None and calls[-1][0] == "batchUpdate", str(LAST_EXIT)[:60])
out, _ = crun(["gsheets", "comment", "--dry-run", "ID", "Tab1!B2", "x"])
check("comment honours --dry-run",
      "insertComment" in json.loads(out)["body"]["requests"][0] and not any(sent), out[:60])
kind, got = direct(lambda: gsheets.Client("ID", service=Threaded()).comment("Tab1!C3", "x"))
check("in-process, comment() returns the thread as `comments` lists it",
      kind == "ok" and (got["id"], got["tab"], got["cell"]) == ("new", "Tab1", "C3"),
      f"{kind}: {got}")

out, _ = crun(["gsheets", "reply", "ID", "open", "Erledigt", "im", "Plan"])
check("reply answers the thread it names, words joined",
      calls[-1][1]["body"]["requests"] == [{"addCommentReply": {
          "commentId": "open", "post": {"content": "Erledigt im Plan"}}}], str(calls[-1][1]))
check("reply says what it did", out.strip() == "replied to comment open", out.strip())
out, _ = crun(["gsheets", "resolve", "ID", "open"])
check("resolve sends the action alone – measured to need no text",
      calls[-1][1]["body"]["requests"][0]["addCommentReply"]["post"] == {"commentAction": "RESOLVE"}
      and out.strip() == "resolved comment open", str(calls[-1][1]["body"]))
crun(["gsheets", "resolve", "ID", "open", "Siehe", "B7"])
check("resolve carries a reason when given one",
      calls[-1][1]["body"]["requests"][0]["addCommentReply"]["post"]
      == {"commentAction": "RESOLVE", "content": "Siehe B7"}, str(calls[-1][1]["body"]))
out, _ = crun(["gsheets", "reopen", "ID", "done"])
check("reopen is the same reply with the other action",
      calls[-1][1]["body"]["requests"][0]["addCommentReply"]["post"] == {"commentAction": "REOPEN"}
      and out.strip() == "reopened comment done", str(calls[-1][1]["body"]))
# Google stacks a second status line on a thread already in that state – measured –
# so a script run twice would litter every thread it touched
out, _ = crun(["gsheets", "resolve", "ID", "done"])
check("resolving a resolved thread sends nothing",
      [name for name, _ in calls] == ["get"]
      and out.strip() == "comment done is already resolved – nothing sent", out.strip())
check("the state is read by its one field",
      calls[0][1].get("fields") == "comments(commentId,status)", str(calls[0][1]))
out, _ = crun(["gsheets", "reopen", "ID", "open", "Nochmal", "prüfen"])
check("reopening an open thread sends nothing, and says where its text can go",
      not any(sent) and "`reply`" in out, out.strip())
crun(["gsheets", "resolve", "ID", "nope"])
check("an id the sheet does not have is refused, pointing at the listing",
      isinstance(LAST_EXIT, str) and "no comment 'nope'" in LAST_EXIT and not any(sent),
      str(LAST_EXIT)[:60])
kind, got = direct(lambda: gsheets.Client("ID", service=Threaded()).resolve("done"))
check("in-process, a resolve with nothing to do returns None", (kind, got) == ("ok", None),
      f"{kind}: {got}")
sent.clear()
out, _ = crun(["gsheets", "resolve", "--dry-run", "ID", "open"])
check("resolve honours --dry-run",
      json.loads(out)["body"]["requests"][0]["addCommentReply"]["post"]
      == {"commentAction": "RESOLVE"} and not any(sent), out[:60])
crun(["gsheets", "reply", "ID", "open", " "])
check("an empty reply is refused", isinstance(LAST_EXIT, str) and "empty" in LAST_EXIT,
      str(LAST_EXIT)[:40])
for cmd, need in (("reply", 2), ("resolve", 1), ("reopen", 1)):
    crun(["gsheets", cmd, "ID"])
    check(f"{cmd} reports missing arguments",
          isinstance(LAST_EXIT, str) and f"expected {need} argument" in LAST_EXIT,
          str(LAST_EXIT)[:50])
run(["gsheets", "get", "--all", "ID", "A1"])
check("--all is refused off `comments`",
      isinstance(LAST_EXIT, str) and "applies to `comments`" in LAST_EXIT, str(LAST_EXIT)[:50])

# --- notes: what an agent CAN put visibly on a cell -------------------------------
print("\n--- notes ---")
TABS = [{"title": "Tab1", "sheetId": 7}, {"title": "It's", "sheetId": 9}]
check("a single cell becomes a one-cell GridRange",
      gsheets.grid_range(TABS, "Tab1!B7") == {"sheetId": 7, "startRowIndex": 6, "endRowIndex": 7,
                                              "startColumnIndex": 1, "endColumnIndex": 2})
check("no tab means the first, and a backwards range is put the right way round",
      gsheets.grid_range(TABS, "C9:B7") == {"sheetId": 7, "startRowIndex": 6, "endRowIndex": 9,
                                            "startColumnIndex": 1, "endColumnIndex": 3})
check("a quoted tab name with a doubled quote resolves",
      gsheets.grid_range(TABS, "'It''s'!$A$1")["sheetId"] == 9)
check("no tab means the first one shown, as the API puts it – a hidden first tab passed over",
      gsheets.grid_range([{**TABS[0], "hidden": True}, TABS[1]], "B2")["sheetId"] == 9)
for bad, why in (("Tab1!A:A", "a whole column"), ("Tab1!A0", "row 0"),
                 ("Nope!A1", "an unknown tab"), ("Tab1!", "no cell at all")):
    kind, msg = direct(lambda bad=bad: gsheets.grid_range(TABS, bad))
    check(f"{why} is refused, not guessed at", kind == "ToolError", f"{kind}: {str(msg)[:50]}")

out, _ = run(["gsheets", "note", "ID", "Tab2!B2", "Bitte", "prüfen"])
req = calls[-1][1]["body"]["requests"][0]["repeatCell"]
check("note sets the note alone on the range, words joined",
      req == {"range": {"sheetId": 8, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 1,
                        "endColumnIndex": 2}, "cell": {"note": "Bitte prüfen"}, "fields": "note"},
      str(req))
check("note says what it did", out.strip() == "note: set on 1 cell(s) in Tab2!B2", out.strip())
check("and reads which tabs are hidden, which a range naming no tab depends on",
      "hidden" in calls[0][1]["fields"], calls[0][1]["fields"])
out, _ = run(["gsheets", "note", "ID", "Tab1!C4:D5", ""])
req = calls[-1][1]["body"]["requests"][0]["repeatCell"]
check("an empty note clears every cell of the range",
      req["cell"] == {} and req["fields"] == "note" and "cleared from 4 cell(s)" in out,
      out.strip())

out, _ = run(["gsheets", "note-many", "ID", '{"Tab1!A1": "eins", "Tab2!B2:B3": "zwei"}'])
check("note-many sends every range in one write after one metadata read",
      [c[0] for c in calls] == ["get", "batchUpdate"]
      and len(calls[-1][1]["body"]["requests"]) == 2, str([c[0] for c in calls]))
check("note-many counts cells, not ranges", "3 cell(s) across 2 range(s), in 1 request" in out,
      out.strip())
for payload in ('["Tab1!A1", "x"]', '{"Tab1!A1": 5}', '{}'):
    run(["gsheets", "note-many", "ID", payload])
    check(f"note-many refuses {payload}, naming itself",
          isinstance(LAST_EXIT, str) and LAST_EXIT.startswith("note-many: expected")
          and not any(sent), str(LAST_EXIT)[:50])
run(["gsheets", "note", "ID", "Tab1!A:A", "x"])
check("a range note cannot read is refused before the sheet is read",
      isinstance(LAST_EXIT, str) and "cannot read a cell range" in LAST_EXIT and not calls,
      f"{str(LAST_EXIT)[:40]} {calls[:1]}")
out, _ = run(["gsheets", "note", "--dry-run", "ID", "Tab1!A1", "x"])
check("note honours --dry-run",
      json.loads(out)["body"]["requests"][0]["repeatCell"]["cell"] == {"note": "x"}
      and not any(sent), out[:60])
for cmd, need in (("note", 2), ("note-many", 1)):
    run(["gsheets", cmd, "ID"])
    check(f"{cmd} reports missing arguments",
          isinstance(LAST_EXIT, str) and f"expected {need} argument" in LAST_EXIT,
          str(LAST_EXIT)[:50])


class Merged(Sheets):
    """One merge, E2:F2 – measured: a note on F2 alone lands nowhere."""

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec({"sheets": [{"properties": {"title": "Tab1", "sheetId": 7}, "merges": [
            {"sheetId": 7, "startRowIndex": 1, "endRowIndex": 2,
             "startColumnIndex": 4, "endColumnIndex": 6}]}]})


merged = gsheets.Client("ID", service=Merged())
for rng, warns, why in (("Tab1!F2", True, "a covered cell alone"),
                        ("Tab1!D1:F3", False, "a range holding the merge's top-left"),
                        ("Tab1!E2", False, "the top-left itself"),
                        ("Tab1!A1", False, "a cell nowhere near it")):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(io.StringIO()):
        merged.note(rng, "x")
    check(f"{why} {'warns' if warns else 'stays silent'} about the merge",
          ("WARNING" in buf.getvalue()) is warns and (not warns or "E2:F2" in buf.getvalue()),
          buf.getvalue().strip()[:70])
calls.clear()
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
    merged.note("Tab1!F2", "x")
check("the merge check rides on the tab read, costing no call of its own",
      [c[0] for c in calls] == ["get", "batchUpdate"] and "merges" in calls[0][1]["fields"],
      str([c[0] for c in calls]))


print("\n=== export ===")


class Tabs(Sheets):
    """Three tabs for `export`: a plain one, one hiding its gridlines, a hidden one."""

    def get(self, **kw):
        calls.append(("get", kw))
        return Exec({"sheets": [
            {"properties": {"title": "Tab1", "sheetId": 7}},
            {"properties": {"title": "Ohne Gitter", "sheetId": 8,
                            "gridProperties": {"hideGridlines": True}}},
            {"properties": {"title": "Vorschau", "sheetId": 9, "hidden": True}}]})


# Two page objects beside the page tree's own /Pages, as Google writes them uncompressed.
PDF = (b"%PDF-1.4\n1 0 obj << /Type /Pages /Count 2 >>\n2 0 obj << /Type /Page >>\n"
       b"3 0 obj << /Type /Page >>\n%%EOF")


class Download:
    def __init__(self, status=200, body=PDF, kind="application/pdf"):
        self.status_code, self.content = status, body
        self.headers = {"content-type": kind}


class Downloads:
    """Answers the export from a script of replies, the last one repeating."""

    def __init__(self, *answers):
        self.answers, self.gets = list(answers), []

    def get(self, url, params=None, timeout=None):
        self.gets.append((url, params))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@contextlib.contextmanager
def downloads(*answers, ql=None):
    """The download seam swapped for a fake, the 429 waits zeroed, Quick Look at `ql`."""
    fake = Downloads(*(answers or (Download(),)))
    real = (gversions.oauth_session, gexport.EXPORT_WAITS, gexport.QLMANAGE)
    gversions.oauth_session = lambda: fake
    gexport.EXPORT_WAITS = (0, 0, 0)
    if ql is not None:
        gexport.QLMANAGE = ql
    try:
        yield fake
    finally:
        gversions.oauth_session, gexport.EXPORT_WAITS, gexport.QLMANAGE = real


def picked(p):
    """The download parameters that differ between exports, for a check's detail."""
    return {k: p[k] for k in ("gid", "range", "fitw", "scale", "gridlines") if k in (p or {})}


with downloads() as dl:
    out, _ = run(["gsheets", "export", "--rev=368", "ID", "Tab1", os.path.join(SCRATCH, "old.pdf")],
                 sheets=Tabs())
check("export --rev asks for that version, the tab looked up as it is now",
      dl.gets and dl.gets[0][1].get("revision") == "368" and dl.gets[0][1].get("gid") == 7
      and "as of version 368" in out, out.strip() or str(LAST_EXIT))
with downloads(Download(400, b"<html>", "text/html")) as dl:
    run(["gsheets", "export", "--rev=999999", "ID", "Tab1", os.path.join(SCRATCH, "none.pdf")],
        sheets=Tabs())
check("a version that is not in the history is said so, not as a bare HTTP 400",
      "no version 999999" in str(LAST_EXIT), str(LAST_EXIT)[:70])
with downloads(Download(400, b"<html>", "text/html")) as dl:
    run(["gsheets", "export", "ID", "Tab1", os.path.join(SCRATCH, "none.pdf")], sheets=Tabs())
check("while a 400 without --rev stays the plain answer", "HTTP 400" in str(LAST_EXIT),
      str(LAST_EXIT)[:70])
run(["gsheets", "get", "--rev=3", "ID", "A1"])
check("--rev is refused off the two commands it serves",
      "applies to `name-version` and `export`" in str(LAST_EXIT), str(LAST_EXIT)[:60])


out_pdf = os.path.join(SCRATCH, "tab.pdf")
with downloads() as dl:
    out, err = run(["gsheets", "export", "ID", "Tab1", out_pdf], sheets=Tabs())
params = dl.gets[0][1] if dl.gets else {}
with open(out_pdf, "rb") as f:
    written = f.read()
check("export writes the PDF it downloaded and names its page count",
      written == PDF and "2 page(s)" in out and LAST_EXIT is None, out.strip() or str(LAST_EXIT))
check("export downloads the tab by its gid, fitted to the width, gridlines on as in the editor",
      len(dl.gets) == 1 and params.get("gid") == 7 and params.get("exportFormat") == "pdf"
      and params.get("fitw") == "true" and params.get("gridlines") == "true"
      and "range" not in params and "scale" not in params, str(picked(params)))
check("export learns whether the tab is hidden from the same read that finds its gid",
      [c[0] for c in calls] == ["get"] and "hidden" in calls[0][1]["fields"],
      str([c[1].get("fields") for c in calls]))

with downloads() as dl:
    run(["gsheets", "export", "ID", "Ohne Gitter", out_pdf], sheets=Tabs())
check("export leaves the gridlines off a tab that hides them",
      dl.gets and dl.gets[0][1].get("gridlines") == "false" and dl.gets[0][1].get("gid") == 8,
      str(picked(dl.gets[0][1] if dl.gets else {})))

for target, expect in (("Tab1!$A$1:C12", "A1:C12"), ("'Tab1'!B2:D4", "B2:D4"),
                       ("Tab1!h40:a1", "A1:H40"), ("Tab1!C3", "C3:C3")):
    with downloads() as dl:
        run(["gsheets", "export", "ID", target, out_pdf], sheets=Tabs())
    got = dl.gets[0][1] if dl.gets else {}
    check(f"export sends {target} as the tab's gid plus range {expect}",
          got.get("gid") == 7 and got.get("range") == expect, str(picked(got)))

with downloads() as dl:
    run(["gsheets", "export", "ID", "'Ohne Gitter'", out_pdf], sheets=Tabs())
got = dl.gets[0][1] if dl.gets else {}
check("export takes a tab name quoted as A1 quotes it, with no cells after it",
      got.get("gid") == 8 and "range" not in got, str(picked(got)) or str(LAST_EXIT))

for target, words, why in (("Vorschau", ("hidden", "blank page"), "a hidden tab"),
                           ("Nichts", ("no tab named 'Nichts'", "'Tab1'"), "an unknown tab")):
    with downloads() as dl:
        run(["gsheets", "export", "ID", target, out_pdf], sheets=Tabs())
    check(f"export refuses {why} with the reason and downloads nothing",
          all(w in str(LAST_EXIT) for w in words) and not dl.gets, str(LAST_EXIT)[:90])

with downloads() as dl:
    run(["gsheets", "export", "ID", "Tab1", os.path.join(SCRATCH, "tab.jpg")], sheets=Tabs())
check("export refuses a format it cannot write before any call",
      ".pdf or .png" in str(LAST_EXIT) and not calls and not dl.gets, str(LAST_EXIT))

os.remove(out_pdf)
with downloads(Download(429, b"<html>", "text/html"), Download(429, b"<html>", "text/html"),
               Download()) as dl:
    out, err = run(["gsheets", "export", "ID", "Tab1", out_pdf], sheets=Tabs())
check("export waits out a throttled download, saying so each time, and then writes it",
      len(dl.gets) == 3 and err.count("waiting") == 2 and os.path.exists(out_pdf),
      err.strip().replace("\n", " | ")[:120])

os.remove(out_pdf)
with downloads(Download(429, b"<html>", "text/html")) as dl:
    run(["gsheets", "export", "ID", "Tab1", out_pdf], sheets=Tabs())
check("export gives up after its waits, naming the throttle, and writes nothing",
      len(dl.gets) == 4 and "HTTP 429" in str(LAST_EXIT) and not os.path.exists(out_pdf),
      str(LAST_EXIT)[:90])

with downloads(Download(200, b"<html>login</html>", "text/html; charset=utf-8")) as dl:
    run(["gsheets", "export", "ID", "Tab1", out_pdf], sheets=Tabs())
check("export refuses an answer that is not a PDF, and writes nothing",
      "not a PDF" in str(LAST_EXIT) and not os.path.exists(out_pdf), str(LAST_EXIT)[:90])

with downloads() as dl:
    run(["gsheets", "export", "ID", "Tab1", os.path.join(SCRATCH, "missing", "tab.pdf")],
        sheets=Tabs())
check("export reports a path it cannot write as one line, not a traceback",
      str(LAST_EXIT).startswith("export: cannot write"), str(LAST_EXIT)[:90])

# A write that fails partway – a full disk – must leave an earlier export whole.
write_bytes = gexport.write_bytes


def half_then_full(path, data):
    write_bytes(path, data[:10])
    raise OSError(28, "No space left on device")


with open(out_pdf, "wb") as f:
    f.write(b"earlier export")
gexport.write_bytes = half_then_full
try:
    with downloads() as dl:
        run(["gsheets", "export", "ID", "Tab1", out_pdf], sheets=Tabs())
finally:
    gexport.write_bytes = write_bytes
with open(out_pdf, "rb") as f:
    kept = f.read()
check("a write that fails partway leaves the earlier file whole and no part file behind",
      kept == b"earlier export" and not os.path.exists(out_pdf + ".part")
      and "No space left" in str(LAST_EXIT), f"{kept[:20]!r} {str(LAST_EXIT)[:60]}")

# Stands in for Quick Look: logs its arguments, then renders by copying, as qlmanage names it.
fake_ql = os.path.join(SCRATCH, "qlmanage")
ql_log = os.path.join(SCRATCH, "ql.log")
with open(fake_ql, "w") as f:
    f.write(f'#!/bin/sh\necho "$@" > "{ql_log}"\ncp "$6" "$5/$(basename "$6").png"\n')
os.chmod(fake_ql, 0o755)
out_png = os.path.join(SCRATCH, "tab.png")
with downloads(ql=fake_ql) as dl:
    out, err = run(["gsheets", "export", "ID", "Tab1", out_png], sheets=Tabs())
got = dl.gets[0][1] if dl.gets else {}
with open(ql_log) as f:
    ql_args = f.read().split()
check("export renders a PNG fitted to one page, through Quick Look at the set width",
      os.path.exists(out_png) and got.get("scale") == "4" and "fitw" not in got
      and ql_args[:3] == ["-t", "-s", str(gexport.PNG_WIDTH)], f"{picked(got)} {ql_args[:3]}")
check("export says when a PNG kept only the first of several pages",
      "first of 2 pages" in err, err.strip())

with downloads(ql=os.path.join(SCRATCH, "no-quick-look")) as dl:
    run(["gsheets", "export", "ID", "Tab1", out_png], sheets=Tabs())
check("export refuses a PNG without Quick Look before downloading, pointing to a PDF",
      "Quick Look" in str(LAST_EXIT) and ".pdf" in str(LAST_EXIT) and not dl.gets,
      str(LAST_EXIT)[:90])

silent_ql = os.path.join(SCRATCH, "qlmanage-silent")
with open(silent_ql, "w") as f:
    f.write("#!/bin/sh\nexit 0\n")
os.chmod(silent_ql, 0o755)
with downloads(ql=silent_ql) as dl:
    run(["gsheets", "export", "ID", "Tab1", os.path.join(SCRATCH, "none.png")], sheets=Tabs())
check("export notices when Quick Look exits cleanly yet renders nothing",
      "rendered no PNG" in str(LAST_EXIT), str(LAST_EXIT)[:90])

real_run = gexport.subprocess.run


def hung(*a, **k):
    raise gexport.subprocess.TimeoutExpired(a[0], k.get("timeout"))


gexport.subprocess.run = hung
try:
    with downloads(ql=fake_ql) as dl:
        run(["gsheets", "export", "ID", "Tab1", os.path.join(SCRATCH, "hung.png")], sheets=Tabs())
finally:
    gexport.subprocess.run = real_run
check("a Quick Look that hangs ends in one line pointing to a PDF, and leaves no file",
      "did not finish rendering" in str(LAST_EXIT) and ".pdf" in str(LAST_EXIT)
      and not os.path.exists(os.path.join(SCRATCH, "hung.png"))
      and not os.path.exists(os.path.join(SCRATCH, "hung.png.part")), str(LAST_EXIT)[:90])

check("pdf_pages counts page objects, not the page tree",
      gexport.pdf_pages(PDF) == 2 and gexport.pdf_pages(b"<html>") == 0)

print("\n=== what_if (fake API) ===")


class Live(Sheets):
    """A one-tab sheet that keeps each cell's userEnteredValue across calls."""

    def __init__(self, cells):
        super().__init__()
        self.grid, self.lose, self.broken = dict(cells), 0, 0

    def get(self, **kw):
        calls.append(("get", kw))
        if kw.get("includeGridData") and self.broken:
            self.broken -= 1
            raise ConnectionResetError("connection reset")
        if not kw.get("includeGridData"):
            return Exec({"properties": {"locale": "de_DE"},
                         "sheets": [{"properties": {"sheetId": 7, "title": "Tab1"}}]})
        rows = [{"values": [{"userEnteredValue": self.grid[(r, c)]} if (r, c) in self.grid
                            else {} for c in range(4)]} for r in range(3)]
        return Exec({"sheets": [{"properties": {"sheetId": 7, "title": "Tab1"},
                                 "data": [{"startRow": 0, "startColumn": 0, "rowData": rows}]}]})

    def values(self):
        live = self

        class V(Values):
            def batchUpdate(self, **kw):
                calls.append(("values.batchUpdate", kw))

                class Write(Exec):
                    """Lands only once sent – a dry run never is."""

                    def execute(self, **k):
                        for d in kw["body"]["data"]:
                            _, (r0, c0, _, _) = gsheets.a1_cells(d["range"])
                            for i, row in enumerate(d["values"]):
                                for j, v in enumerate(row):
                                    live.grid[(r0 + i, c0 + j)] = (
                                        {"formulaValue": v} if str(v).startswith("=") else
                                        {"numberValue": v} if isinstance(v, (int, float))
                                        else {"stringValue": v})
                        return super().execute(**k)
                return Write({"totalUpdatedCells": 1}, body=kw["body"])
        return V()

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        live = self

        class Restore(Exec):
            def execute(self, **k):
                if live.lose:
                    live.lose -= 1
                    raise gauth.ToolError("the write went out, but no answer came back "
                                          "(TimeoutError), so it may have landed.")
                for req in kw["body"]["requests"]:
                    u = req["updateCells"]
                    g = u["range"]
                    for i, row in enumerate(u["rows"]):
                        for j, cell in enumerate(row["values"]):
                            key = (g["startRowIndex"] + i, g["startColumnIndex"] + j)
                            if "userEnteredValue" in cell:
                                live.grid[key] = cell["userEnteredValue"]
                            else:
                                live.grid.pop(key, None)
                return {"replies": []}
        return Restore({}, body=kw["body"])


real_sleep, gsheets.time.sleep = gsheets.time.sleep, lambda s: None
start = {(0, 0): {"numberValue": 1}, (0, 1): {"formulaValue": "=A1*2"},
         (0, 2): {"stringValue": "1.5"}}
sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
with probe.what_if({"Tab1!A1": 5, "Tab1!C1:D1": [[7, "x"]]}):
    inside = dict(sheet.grid)
check("what_if writes the trial values for the block",
      inside[(0, 0)] == {"numberValue": 5} and inside[(0, 3)] == {"stringValue": "x"},
      str(inside))
check("and puts back exactly what each cell held – a number, a formula, text that looks "
      "like a number, an empty cell", sheet.grid == start, str(sheet.grid))
check("through userEnteredValue, never through `values`, which would parse the text anew",
      [c[0] for c in calls].count("values.batchUpdate") == 1
      and calls[-2][0] == "batchUpdate", str([c[0] for c in calls]))

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
try:
    with probe.what_if({"Tab1!A1": 9}):
        raise RuntimeError("probe failed")
    passed = False
except RuntimeError:
    passed = True
check("an exception inside the block still restores, then passes through",
      passed and sheet.grid == start, str(sheet.grid))

sheet = Live(start)
sheet.lose = 2
calls.clear()
probe = gsheets.Client("ID", service=sheet)
with probe.what_if({"Tab1!A1": 3}):
    pass
check("a restore whose answer was lost is sent again until it lands",
      sheet.grid == start and [c[0] for c in calls].count("batchUpdate") == 3,
      str([c[0] for c in calls]))

sheet = Live(start)
sheet.lose = 9
calls.clear()
probe = gsheets.Client("ID", service=sheet)
try:
    with probe.what_if({"Tab1!A1": 3}):
        pass
    said = ""
except gauth.ToolError as err:
    said = str(err)
check("a restore that never lands is said, naming the range still on trial",
      "could not put back Tab1!A1" in said and "trial values" in said, said[:80])

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
try:
    with probe.what_if({"Tab1!A1": 5, "Tab1!C1": 7}):
        sheet.grid[(0, 0)] = {"numberValue": 42}     # another write lands during the trial
    said = ""
except gauth.ToolError as err:
    said = str(err)
check("a range another write changed during the trial is left as it is, the rest put back",
      sheet.grid[(0, 0)] == {"numberValue": 42} and sheet.grid[(0, 2)] == {"stringValue": "1.5"},
      str(sheet.grid))
check("and named, with what it held before the trial", "Tab1!A1 changed during the trial" in said
      and '"numberValue": 1' in said and "Tab1!C1" not in said.split("Before")[0], said[:120])

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
with probe.what_if({"Tab1!A1": 5}):
    with probe.what_if({"Tab1!A1": 7}):
        pass
check("trials nested on one cell each put back what they found", sheet.grid == start,
      str(sheet.grid))

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
with probe.what_if({"Tab1!A1": 5}):
    sheet.broken = 1                                  # the read just before the restore fails
check("a read failing before the restore does not stop it putting everything back",
      sheet.grid == start, str(sheet.grid))
names = [c[0] for c in calls]
check("a trial reads once before its write – tabs and cells in one call, against a quota of calls",
      names[:names.index("values.batchUpdate")] == ["get"], str(names))
check("and that read says which tabs are hidden, which a range naming no tab depends on",
      "hidden" in calls[0][1]["fields"], calls[0][1]["fields"])

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet)
with probe.what_if({"Tab1!A1": 5}):
    sheet.broken = 2                                  # and the check after the restore too
check("a check that cannot read after an acknowledged restore raises nothing",
      sheet.grid == start, str(sheet.grid))

sheet = Live(start)
calls.clear()
probe = gsheets.Client("ID", service=sheet, dry=True)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    try:
        with probe.what_if({"Tab1!A1": 3}):
            pass
    except gsheets.DryRun:
        pass
check("a dry run previews the trial write and restores nothing it never wrote",
      sheet.grid == start and not any(c[0] == "batchUpdate" for c in calls)
      and '"dry-run": true' in out.getvalue(), str([c[0] for c in calls]))
gsheets.time.sleep = real_sleep

print("\n=== Apps Script (fake API) ===")
import gscripts  # noqa: E402

# What Google gives a new bound project, whatever zone its spreadsheet runs on – measured
MANIFEST = {"name": "appsscript", "type": "JSON",
            "source": '{"timeZone": "America/New_York", "runtimeVersion": "V8"}'}


class Projects:
    """The Apps Script API's `projects`, holding one project's files like the real one."""

    def __init__(self, parent="ID"):
        self.files, self.parent, self.made = [], parent, 0

    def create(self, body=None):
        calls.append(("script.create", body))
        self.made += 1
        self.files = [dict(MANIFEST)]
        return Exec({"scriptId": "S1", "parentId": body["parentId"]}, body=body)

    def get(self, scriptId=None):
        calls.append(("script.get", scriptId))
        return Exec({"scriptId": scriptId, "parentId": self.parent})

    def getContent(self, scriptId=None):
        calls.append(("script.getContent", scriptId))
        # What the API adds beside the code, which must not count as an edit
        return Exec({"scriptId": scriptId, "files": [
            dict(f, functionSet={"values": []}, updateTime="2026-12-10T00:00:00Z")
            for f in self.files]})

    def updateContent(self, scriptId=None, body=None):
        calls.append(("script.updateContent", body))
        project = self

        class Applied(Exec):
            """Changes the project only once sent, as the API does – a dry run never is."""

            def execute(self, **kw):
                project.files = [dict(f) for f in body["files"]]
                return super().execute(**kw)

        return Applied({"scriptId": scriptId, "files": [dict(f) for f in body["files"]]},
                       body=body)


class Recorded(Sheets):
    """A spreadsheet that keeps developer metadata across calls, as the real one does."""

    def __init__(self):
        super().__init__()
        self.metadata = []

    def get(self, **kw):
        if "developerMetadata" in (kw.get("fields") or ""):
            calls.append(("get", kw))
            return Exec({"properties": {"title": "Model", "timeZone": "Arctic/Longyearbyen"},
                         "developerMetadata": [dict(m) for m in self.metadata]})
        return super().get(**kw)

    def batchUpdate(self, **kw):
        calls.append(("batchUpdate", kw))
        replies = []
        for r in kw["body"]["requests"]:
            if "createDeveloperMetadata" in r:
                m = dict(r["createDeveloperMetadata"]["developerMetadata"], metadataId=11)
                self.metadata.append(m)
                replies.append({"createDeveloperMetadata": {"developerMetadata": m}})
            elif "updateDeveloperMetadata" in r:
                u = r["updateDeveloperMetadata"]
                wanted = u["dataFilters"][0]["developerMetadataLookup"]["metadataId"]
                for m in self.metadata:
                    if m["metadataId"] == wanted:
                        m["metadataValue"] = u["developerMetadata"]["metadataValue"]
                replies.append({})
        return Exec({"replies": replies}, body=kw.get("body"))

    def record(self):
        return [json.loads(m["metadataValue"]) for m in self.metadata]


def script_dir(**files):
    d = tempfile.mkdtemp(dir=SCRATCH)
    for name, text in files.items():
        with open(os.path.join(d, name.replace("__", ".")), "w") as f:
            f.write(text)
    return d


real_scripts_api = gscripts.api
projects, book = Projects(), Recorded()
gscripts.api = lambda: projects

out, _ = run(["gsheets", "script", "ID"], sheets=book)
check("`script` says when nothing is recorded, and how to get there",
      "no Apps Script project is recorded" in out and "script-push" in out, out.strip()[:70])

src = script_dir(Code__gs="function onEdit(e) {}\n")
out, _ = run(["gsheets", "script-push", "ID", src], sheets=book)
check("a first push creates the project bound to the spreadsheet, titled after it",
      ("script.create", {"title": "Model", "parentId": "ID"}) in calls, str(calls[:3]))
check("and records its id on the spreadsheet before pushing the code",
      [c[0] for c in calls].index("batchUpdate")
      < [c[0] for c in calls].index("script.updateContent"), str([c[0] for c in calls]))
check("the record is document-level developer metadata, readable without the script scope",
      book.metadata[0]["location"] == {"spreadsheet": True}
      and book.metadata[0]["visibility"] == "DOCUMENT", str(book.metadata[0])[:90])
pushed_manifest = json.loads(next(f["source"] for f in projects.files if f["type"] == "JSON"))
check("a new project's manifest runs in its spreadsheet's time zone, not Google's default",
      pushed_manifest == {"timeZone": "Arctic/Longyearbyen", "runtimeVersion": "V8"},
      str(pushed_manifest))
check("the push reports what it added and changed", "created Apps Script project S1" in out
      and "added Code.gs; changed appsscript.json" in out, out.strip())
check("one record, carrying the id and what was pushed",
      len(book.metadata) == 1 and book.record()[0]["scriptId"] == "S1"
      and book.record()[0]["digest"] == gscripts.digest(projects.files), str(book.record()))

out, _ = run(["gsheets", "script-push", "ID", src], sheets=book)
check("a second push of the same files sends nothing",
      "nothing to push" in out and not any(sent), out.strip())
check("and creates no second project", projects.made == 1, str(projects.made))

out, _ = run(["gsheets", "script", "ID"], sheets=book)
check("`script` lists the recorded project's files with the editor link",
      "script S1" in out and "script.google.com/d/S1/edit" in out
      and "Code.gs  SERVER_JS" in out and "appsscript.json  JSON" in out, out.strip())

def edit_by_hand(source):
    """What an edit in the script editor does to the project's Code file."""
    projects.files = [dict(f, source=source) if f["name"] == "Code" else f
                      for f in projects.files]


edit_by_hand("function onEdit(e) { /* by hand */ }\n")
run(["gsheets", "script-push", "ID", src], sheets=book)
check("a push refuses once the project was edited in the editor since",
      "changed since it was last pulled or pushed" in str(LAST_EXIT)
      and not any(c[0] == "script.updateContent" for c in calls), str(LAST_EXIT)[:80])

dst = script_dir(Old__gs="x")
out, err = run(["gsheets", "script-pull", "ID", dst], sheets=book)
check("a pull writes every project file under its local name",
      open(os.path.join(dst, "Code.gs")).read().endswith("/* by hand */ }\n")
      and os.path.exists(os.path.join(dst, "appsscript.json")), out.strip())
check("and names, without deleting, a script file the project lacks",
      "Old.gs" in err and os.path.exists(os.path.join(dst, "Old.gs")), err.strip())
os.remove(os.path.join(dst, "Old.gs"))

with open(os.path.join(dst, "Helper.gs"), "w") as f:
    f.write("function helper() {}\n")
out, _ = run(["gsheets", "script-push", "ID", dst], sheets=book)
check("after a pull the push goes through, reporting just what it adds",
      out.strip() == "pushed: added Helper.gs", out.strip())

os.remove(os.path.join(dst, "Helper.gs"))
out, _ = run(["gsheets", "script-push", "ID", dst], sheets=book)
check("a file left out of the directory is removed from the project, and said so",
      "removed Helper.gs" in out and not any(f["name"] == "Helper" for f in projects.files),
      out.strip())

edit_by_hand("// edited by hand\n")
out, _ = run(["gsheets", "script-push", "--force", "ID", dst], sheets=book)
check("--force overwrites an edit made in the editor", "changed Code.gs" in out, out.strip())

busy = script_dir(Code__gs="// unpushed work\n", README__md="notes")
run(["gsheets", "script-pull", "ID", busy], sheets=book)
check("a pull leaves alone a local file that differs from the project's, naming it",
      "Code.gs in" in str(LAST_EXIT)
      and open(os.path.join(busy, "Code.gs")).read() == "// unpushed work\n", str(LAST_EXIT)[:80])
out, _ = run(["gsheets", "script-pull", "--force", "ID", busy], sheets=book)
project_code = next(f["source"] for f in projects.files if f["name"] == "Code")
check("--force overwrites it, and a file beside the code is no obstacle to a pull",
      open(os.path.join(busy, "Code.gs")).read() == project_code and "pulled" in out,
      out.strip()[:60])
plain = os.path.join(SCRATCH, "plain.txt")
open(plain, "w").close()
run(["gsheets", "script-pull", "ID", plain], sheets=book)
check("a pull into a file is refused", "is a file, not a directory" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])

# A copy of the spreadsheet carries its metadata, so its record names the original's project.
copied, original = Recorded(), Projects(parent="ORIGINAL")
copied.metadata = [dict(m) for m in book.metadata]
original.files = [dict(f) for f in projects.files]
gscripts.api = lambda: original
refused = []
for argv in (["script", "ID"], ["script-pull", "ID", script_dir()], ["script-push", "ID", src]):
    run(["gsheets", *argv], sheets=copied)
    refused.append("bound to ORIGINAL" in str(LAST_EXIT))
check("on a copy carrying the original's record, every command refuses rather than reach it",
      all(refused) and not any(c[0] == "script.updateContent" for c in calls), str(refused))
gscripts.api = lambda: projects

out, _ = run(["gsheets", "script-push", "--dry-run", "ID", script_dir(Code__gs="// new\n")],
             sheets=book)
check("a dry run previews the replacement and sends nothing",
      not any(sent) and "// new" in out, out[:80])

tidy = script_dir()
run(["gsheets", "script-pull", "--dry-run", "ID", tidy], sheets=book)
check("a dry-run pull writes no file and sends nothing", not os.listdir(tidy) and not any(sent),
      str(os.listdir(tidy)))

# A push that landed while its record write did not: the record lags, the project does not.
book.metadata[0]["metadataValue"] = json.dumps(dict(book.record()[0], digest="stale"))
out, _ = run(["gsheets", "script-push", "ID", dst], sheets=book)
check("a project that already holds the directory's files is no conflict, however old the record",
      "nothing to push" in out and book.record()[0]["digest"] == gscripts.digest(projects.files)
      and not any(c[0] == "script.updateContent" for c in calls), out.strip())

with open(os.path.join(dst, "Latin1.gs"), "wb") as f:
    f.write("// Größe\n".encode("latin-1"))
run(["gsheets", "script-push", "ID", dst], sheets=book)
check("a file that is not UTF-8 is refused by name, not with a traceback",
      "Latin1.gs is not UTF-8" in str(LAST_EXIT), str(LAST_EXIT)[:60])
os.remove(os.path.join(dst, "Latin1.gs"))


class Unanswered(Projects):
    """A create that went out and got no answer – SendOnce's refusal to resend it."""

    def create(self, body=None):
        calls.append(("script.create", body))

        class Lost:
            def execute(self, **kw):
                raise gauth.ToolError("the write went out, but no answer came back "
                                      "(TimeoutError), so it may have landed.")
        return Lost()


class Unwritable(Recorded):
    """A spreadsheet whose metadata write fails – the network gone after the create."""

    def batchUpdate(self, **kw):
        raise ConnectionResetError("connection reset")


mute = Projects()
gscripts.api = lambda: mute
run(["gsheets", "script-push", "ID", src], sheets=Unwritable())
check("a project created but not recorded is named, with the adopt that records it",
      "created project S1" in str(LAST_EXIT) and "`script-adopt S1`" in str(LAST_EXIT),
      str(LAST_EXIT)[:80])

lost, unrecorded = Unanswered(), Recorded()
gscripts.api = lambda: lost
run(["gsheets", "script-push", "ID", src], sheets=unrecorded)
check("a create whose answer was lost says to look for the project and adopt it, not to push again",
      "script-adopt" in str(LAST_EXIT) and "second one" in str(LAST_EXIT)
      and not unrecorded.metadata, str(LAST_EXIT)[:80])
gscripts.api = lambda: projects

run(["gsheets", "script-push", "ID", script_dir(Code__gs="x", README__md="notes")], sheets=book)
check("a directory holding anything else is refused, since a push replaces everything",
      "README.md" in str(LAST_EXIT) and not any(sent), str(LAST_EXIT)[:80])

run(["gsheets", "script-push", "ID", script_dir(Code__gs="a", Code__js="b")], sheets=book)
check("two local files for one project file are refused",
      "same project file 'Code'" in str(LAST_EXIT), str(LAST_EXIT)[:80])

try:
    gscripts.local_path(SCRATCH, {"name": "../evil", "type": "SERVER_JS"})
    escaped = ""
except gauth.ToolError as err:
    escaped = str(err)
check("a project file whose name leads out of the directory is never written",
      "no path inside" in escaped, escaped[:60])

fresh, stranger = Recorded(), Projects(parent="OTHER")
stranger.files = [dict(MANIFEST)]     # every real project holds one
gscripts.api = lambda: stranger
run(["gsheets", "script-adopt", "ID", "S9"], sheets=fresh)
check("adopting a project bound to another file is refused, naming it",
      "bound to OTHER" in str(LAST_EXIT) and not fresh.metadata, str(LAST_EXIT)[:80])

stranger.parent = None
run(["gsheets", "script-adopt", "ID", "S9"], sheets=fresh)
check("and so is a standalone project", "is standalone" in str(LAST_EXIT) and not fresh.metadata,
      str(LAST_EXIT)[:60])

stranger.parent = "ID"
out, _ = run(["gsheets", "script-adopt", "ID", "S9"], sheets=fresh)
check("a project made in the editor is recorded once it proves bound here",
      fresh.record() == [{"scriptId": "S9"}], str(fresh.record()))
run(["gsheets", "script-push", "ID", src], sheets=fresh)
check("and its first push waits for a pull, so nothing made by hand is lost unseen",
      "`script-pull` it first" in str(LAST_EXIT) and not any(sent), str(LAST_EXIT)[:80])

run(["gsheets", "script-adopt", "ID", "S10"], sheets=fresh)
check("a second adopt does not silently replace the record",
      "already records project S9" in str(LAST_EXIT), str(LAST_EXIT)[:80])
run(["gsheets", "script-adopt", "--force", "ID", "S10"], sheets=fresh)
check("--force replaces it", fresh.record() == [{"scriptId": "S10"}], str(fresh.record()))
run(["gsheets", "script-pull", "ID", script_dir()], sheets=fresh)
out, _ = run(["gsheets", "script-adopt", "ID", "S10"], sheets=fresh)
check("adopting the recorded project again changes nothing, keeping what was pulled",
      "recorded on this spreadsheet already" in out and "digest" in fresh.record()[0]
      and not any(sent), out.strip())
check("each command is a Client method too, under the name a caller would guess",
      all(callable(getattr(gsheets.Client, m, None))
          for m in ("script", "script_pull", "script_push", "script_adopt")))

run(["gsheets", "get", "--force", "ID", "A1"])
check("--force is refused off the three commands it serves",
      "applies to `script-pull`, `script-push` and `script-adopt`" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])

gscripts.api = real_scripts_api
try:
    gscripts.api()
    check("without the scope the commands name the auth.py option that adds it", False)
except gauth.ToolError as err:
    check("without the scope the commands name the auth.py option that adds it",
          "auth.py" in str(err) and str(err).split("  once")[0].endswith("--scripts"),
          str(err)[:80])

print("\nFAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
