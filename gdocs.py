#!/usr/bin/env python3
"""Minimal Google Docs CLI, authorized via auth.py (token.json beside this script).

Usage:
  gdocs whoami                                # the token's Google account, and any others here
  gdocs create  <title>                       # create a new document, prints its URL
  gdocs copy    <file> <title>                # copy any file, prints the copy's URL –
                                              #   --into=<folder> places it, else beside it
  gdocs rename  <file> <title>                # a new name, printing the old one
  gdocs trash   <file>                        # into the bin, a folder with what it holds
  gdocs untrash <file>                        # back out of the bin, where it was – below
  gdocs info    <doc>                         # title, tabs, end index, heading outline
  gdocs get     <doc>                         # print the text
  gdocs index   <doc>                         # print the text with the indices edits need
  gdocs json    <doc>                         # raw document JSON (escape hatch)
  gdocs append  <doc> <text>                  # add text at the end, prints the range written
  gdocs insert  <doc> <index> <text>          # insert text at an index
  gdocs replace <doc> <find> <new>            # replace every occurrence, prints the count
  gdocs delete  <doc> <start> <end>           # delete a range (end-exclusive)
  gdocs style   <doc> <start> <end> <style>   # paragraph style: TITLE, HEADING_1 … NORMAL_TEXT
  gdocs format  <doc> <start> <end> <json>    # text style, e.g. '{"bold":true}' or
                                              #   '{"link":{"url":"https://…"}}'
  gdocs batch   <doc> <json>                  # raw batchUpdate requests (escape hatch)
  gdocs accept  <doc> <id> [<id> …]           # accept pending suggestions, ids from `index`
  gdocs reject  <doc> <id> [<id> …]           # reject them
  gdocs withdraw <doc> <id> [<id> …]          # withdraw your own, leaving no trace
  gdocs comments <doc>                        # open comment threads, each with its text
                                              #   and index range (--all adds resolved, --json)
  gdocs comment <doc> <start> <end> <text>    # start a thread on that range
  gdocs reply   <doc> <comment-id> <text>     # answer a thread
  gdocs resolve <doc> <comment-id> [text]     # mark it resolved, optionally saying why
  gdocs reopen  <doc> <comment-id> [text]     # and back
  gdocs versions <doc>                        # list version history, names included (--json too)
  gdocs name-version <doc> <label>            # name the current version (--rev=<id> an
                                              #   older one, and with "" clears it) – macOS only
  gdocs export  <doc> <file>                  # a tab as the editor downloads it, with its
                                              #   page count: .pdf, or .png on macOS – below

Without a subprocess – every command is a `Document` method:

    from gdocs import Document
    doc = Document(url_or_id)          # tab="…" scopes it, as --tab does
    doc.append("Text")
    doc.replace("alt", "neu")

`Document` returns data rather than printing and raises ToolError instead of
exiting, so a guard cannot take its caller down. `create()` is a module
function, since it has no document yet. `api()` hands out the API's
`documents()` collection, already retrying – so `api().get(documentId=…)`,
never `api().documents()`.

<doc> may be a full docs.google.com URL or a bare document id. Pass --tab=<id>
(ids come from `info`) to work on a tab other than the first – without it every
command reads and writes the first tab, which is the only one most docs have.
The exception is `replace`, which spans EVERY tab unless --tab narrows it, so on
a multi-tab document it changes text in tabs you never looked at.
A bare -- ends the flags, for text that itself starts with --tab=.
--dry-run prints the request a writing command would send, and sends nothing.
Reads still happen, so `append --dry-run` shows the index it really computed.
GAPI_ACCOUNT=<address> before a command runs it as another Google account
authorized here – `whoami` lists them, and an error for a document this account
cannot see or open names the others.

Every position is an index into the document, and EVERY EDIT SHIFTS THE ONES
AFTER IT. So:
  • Re-read `index` after each edit. An index measured before an insert points
    somewhere else afterwards – nothing errors, the text just lands wrong.
  • Within one `batch`, requests apply in order, each seeing what the previous
    one left behind. Order index-bearing requests back to front, highest index
    first; `batch` warns when it spots rising ones.
  • `replace` needs no indices at all, so it is the safer way to change text
    that is already there. It covers every tab unless --tab narrows it.
Indices count UTF-16 units: an emoji or other astral character advances the
index by 2 where Python's len() counts 1. `append`/`insert` report the range
they wrote, already counted that way.

`index` shortens each preview to 70 characters and marks the cut with …, so
match on a line's beginning, never on the whole – `get` prints the full text.

Pending suggestions – text proposed in suggesting mode, not yet accepted – count
in every index, the suggested text and the text it would replace alike, measured.
So `index` shows a paragraph as the indices count it, with a `suggested +` or
`suggested -` row under it giving each suggestion's range and id. `get` marks
them instead, as {++inserted++} and {--deleted--}, a suggested paragraph break as
¶, and says on stderr that it did. `replace` never matches into or across text
proposed for removal, and what it replaces inside a proposed insertion becomes
ordinary text – the rest of that suggestion stays pending, and nothing errors
(measured). Only suggested text is shown so: a suggested style change, or a
suggested table row, gets neither a mark nor an `index` row.

--suggest makes append, insert, replace and delete propose their change instead
of making it – a suggestion the document's editors accept or reject, as `get`
and `index` then show (measured, each arrives as one). batch takes it too, and
Google refuses a request it cannot suggest, a named range say, rather than
apply it as an edit (measured). accept, reject and withdraw settle one by the id
`index` gives – an open one only: Google takes a second settle without an error
and rewrites the record, a rejected suggestion accepted turning ACCEPTED though
its text stays gone (measured). So every write that settles one, batch's too,
checks first that it is still open. Someone else's suggestion is theirs to
settle unless you are asked.

The body always ends in a newline that cannot be deleted or written past, so
the highest usable insert index is one below the document's end index –
`append` works that out for you. Text arrives exactly as given, so start it
with a newline when it should begin its own paragraph.

A paragraph started that way inherits the previous one's named style – append
under a TITLE and the new text is TITLE too, silently. Write all the text
first and style afterwards: styles shift no indices, so one `index` read still
covers every range.

Transient failures (429, 5xx) are retried with backoff on every call;
GAPI_RETRIES sets how many attempts (default 3, 0 disables, capped at 10).
A write that went out and then timed out or lost its connection may have
landed, so it is not sent again – an insert would land twice, a delete take
the text after it – and the command says so instead.
A 429 naming a per-minute quota is instead sat out with fixed announced pauses
(GAPI_QUOTA_WAIT, default "20,40"; 0 turns it off).
GAPI_STATS=1 prints what a run spent against those quotas as it exits, per
API and split into reads and writes, with the count in its busiest 60 seconds –
the only figure a per-minute limit compares against – plus the payload sent.
Set it to a PATH and every process appends there instead, which is what makes
the peak true for a build running several at once; remove the file between runs.

Comments – the threads in the side panel. `comments` lists every thread with
its tab and index range in one read – ready for `delete`, `format` or `--tab` –
and prints the text the thread is on now, and what it was made on where that
differs: the quote is a snapshot. An image, footnote mark or page break in that
text reads as U+FFFC, one character for its one index. A thread inside a
footnote names it, its range counted within the footnote, which `delete` and
`format` cannot reach. Measured: the range follows a paragraph inserted above
it, keeps out text inserted right before it, widens to the new text when
`replace` rewrites the passage, and stays put when the thread is resolved. A
thread whose text was DELETED stays open on no text, which `comments` says –
the Docs pane heads it "original content deleted".

`comment` starts a thread on [start, end) of a tab, highlighted there in the
Docs interface as if made by hand. An empty range is refused, since Google
widens it to the word around it, measured.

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
Caps: 40 named versions a document, 15 a spreadsheet –
each naming prints the count in use, and spending the last one warns. A long
history comes back in part, measured, and `versions` says from which revision.

Exporting – what a tab LOOKS like, for checking a layout by eye or that a one-pager
still fits one page: `export` writes the tab as the editor downloads it, in the
document's own page setup, and prints its page count. A .pdf holds every page and
Claude reads it directly; a .png is the first page alone, through macOS's Quick
Look. One tab at a time – the first, or the one --tab names – where the editor's
own download holds them all, one after another. Measured: an id that names no
tab is exported as the first tab without an error, so `export` checks it first,
and the documents scope alone is refused with HTTP 401 – the token's Drive scope,
read-only as it is, is what lets the download through.

Copying, renaming and trashing – Drive's part, opt-in: `auth.py --files` adds
`drive.file`, which writes only to files these tools made, while the token's
read-only Drive access reads the rest. So `copy` takes any file you can open,
into any folder you can add to – beside the original without --into=<folder> –
while `rename` and `trash` reach the tools' own files; a token with the whole
`drive` scope changes anything its account could by hand. `rename` prints the
old name and the command that puts it back. `trash` moves a file into the bin,
which keeps it for 30 days, a folder with everything in it, named on stderr
before anything is sent; `untrash` brings it back where it was. Nothing deletes
for good, moves or shares. All four take any file, a spreadsheet or a folder
too, and `gsheets` has the same four – its usage text has the measurements.

There is no Markdown or HTML import: text goes in plain and structure is
applied afterwards with `style`/`format`. A converting Drive upload could do it
in one step and is not built. The shared token reads Drive, read-only, for file
chips – an `insertRichLink` through `batch` needs that too, measured.
"""

import json
import re
import sys
from itertools import groupby

# gauth before anything of Google's – it hides the warnings they print on import
import gcomments
import gdrive
import gexport
import gversions
from gauth import (DOCS_SCOPE, DryRun, RetryingRequest, ToolError, account, as_int,
                   credentials, http_error_message, load_json, network_failure,
                   other_accounts, project, require_scope, send, split_flags, token_data)
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

DOC_URL = "https://docs.google.com/document/d/{}/edit"

# What `export` downloads: the editor's own PDF of one tab, in the document's page setup. A
# Drive scope is needed – the documents scope alone draws HTTP 401, drive.readonly is enough
# (measured 2026-12-10).
EXPORT_URL = "https://docs.google.com/document/export"
DRIVE_SCOPES = ("https://www.googleapis.com/auth/drive.readonly",
                "https://www.googleapis.com/auth/drive")

# An element holding one index and no text – an inline image, a footnote mark, a page
# break – as the one character it occupies, in the text a comment is shown on.
OBJECT = "\ufffc"
API_OBJECTS = ("inlineObjectElement", "footnoteReference", "pageBreak", "columnBreak")


def doc_id(ref):
    m = re.search(r"/document/d/([A-Za-z0-9_-]+)", ref)
    return m.group(1) if m else ref


def api():
    require_scope(DOCS_SCOPE, "Google Docs")
    return build("docs", "v1", credentials=credentials(),
                 requestBuilder=RetryingRequest).documents()


def utf16_len(text):
    """Length in UTF-16 units – what the Docs API counts, unlike len()."""
    return len(text.encode("utf-16-le")) // 2


def tabs_of(doc):
    """Flatten the tab tree to [(tabId, title, content)].

    A document from before tabs existed reports no tabs at all, so it is served
    from the legacy top-level body instead and callers never special-case it.
    """
    found = []

    def walk(tabs):
        for tab in tabs or []:
            props = tab.get("tabProperties", {})
            body = tab.get("documentTab", {}).get("body", {})
            found.append((props.get("tabId", ""), props.get("title", ""),
                          body.get("content", [])))
            walk(tab.get("childTabs"))

    walk(doc.get("tabs"))
    if not found:
        found.append(("", "", doc.get("body", {}).get("content", [])))
    return found


def pick_tab(doc, want):
    tabs = tabs_of(doc)
    if not want:
        return tabs[0]
    for tab in tabs:
        if tab[0] == want:
            return tab
    raise ToolError(f"no tab {want!r} in this document – have "
                    f"{', '.join(repr(t[0]) for t in tabs)} (see `gdocs info`)")


def element_text(e):
    """A paragraph element as `get` shows it – a chip as its name, an object as nothing."""
    if "textRun" in e:
        return e["textRun"].get("content", "")
    if "person" in e:
        return e["person"].get("personProperties", {}).get("name", "")
    if "richLink" in e:
        return e["richLink"].get("richLinkProperties", {}).get("title", "")
    return ""


def each_paragraph(content):
    """Every paragraph of `content` in reading order, into table cells and TOCs."""
    for el in content or []:
        if "paragraph" in el:
            yield el
        elif "table" in el:
            for row in el["table"].get("tableRows", []):
                for cell in row.get("tableCells", []):
                    yield from each_paragraph(cell.get("content"))
        elif "tableOfContents" in el:
            yield from each_paragraph(el["tableOfContents"].get("content"))


def suggestion(e):
    """Whether a paragraph element is pending suggested text, as ('+' or '-' or '', its ids).

    The ids sit on the element's own object – textRun, person, richLink – measured
    on a textRun. A replacement is an insertion run followed by a deletion run that
    share one id.
    """
    inner = next((v for v in e.values() if isinstance(v, dict)), {})
    deleted = tuple(inner.get("suggestedDeletionIds") or ())
    inserted = tuple(i for i in inner.get("suggestedInsertionIds") or () if i not in deleted)
    # Text one suggestion inserts and another proposes to remove carries both kinds –
    # unmeasured whether Google sends that, but marking it removed and keeping every id
    # means neither suggestion drops out of `index` or a cleanup working from it.
    if deleted:
        return "-", deleted + inserted
    if inserted:
        return "+", inserted
    return "", ()


# CriticMarkup, the plain-text convention for suggested edits.
MARKS = {"+": ("{++", "++}"), "-": ("{--", "--}")}

# The commands --suggest applies to: the ones that write text, whose suggestions `get` marks and
# `index` lists. Measured: an insert, a delete and a replace each arrive as a suggestion.
SUGGESTABLE = ("append", "insert", "replace", "delete", "batch")

# The requests that settle a suggestion, each by its id, and the commands that send them.
SETTLING = ("acceptSuggestion", "rejectSuggestion", "deleteSuggestion")
SETTLE_COMMANDS = {"accept": "accepted", "reject": "rejected", "withdraw": "withdrew"}

# What a suggesting Document still sends plainly: settles and comment threads, no edits of text.
NEVER_SUGGESTED = SETTLING + ("insertComment", "addCommentReply", "deleteComment")


def mark(text, kind):
    """`text` wrapped as a pending suggestion of that kind, or as it is when settled.

    Each line is wrapped on its own, so the markers never straddle a line break. A
    suggested paragraph break shows as ¶ inside them, the real break after.
    """
    if not kind:
        return text
    opener, closer = MARKS[kind]
    *lines, tail = text.split("\n")
    return "".join([f"{opener}{line}¶{closer}\n" for line in lines]
                   + ([f"{opener}{tail}{closer}"] if tail else []))


def text_of(content, marked=False):
    """Flatten structural elements to plain text, following tables and TOCs.

    Plain, the text runs pending suggestions together with what they would
    replace – `drindarin` – as the indices count them. `marked` wraps them the
    way `get` prints them instead: {++inserted++} and {--deleted--}.
    """
    out = []
    for el in each_paragraph(content):
        elements = el["paragraph"].get("elements", [])
        if marked:
            out.extend(mark("".join(map(element_text, group)), kind)
                       for kind, group in groupby(elements, key=lambda e: suggestion(e)[0]))
        else:
            out.extend(map(element_text, elements))
    return "".join(out)


def suggestions_in(content):
    """Every pending suggestion in `content` as (start, end, '+' or '-', text, ids).

    Adjacent runs of one suggestion – split by a style change, say – come back as
    one span, so each row `index` prints is one piece of suggested text.
    """
    found = []
    for el in each_paragraph(content):
        for (kind, ids), group in groupby(el["paragraph"].get("elements", []), key=suggestion):
            group = list(group)
            if kind:
                found.append((group[0].get("startIndex", 0), group[-1].get("endIndex", 0), kind,
                              "".join(map(element_text, group)), ids))
    return found


def named_style(el):
    return el.get("paragraph", {}).get("paragraphStyle", {}).get("namedStyleType", "")


def end_index(content):
    """Index just past the body's final newline, which cannot be written at."""
    return max((el.get("endIndex", 1) for el in content or []), default=1)


def location(index, tab):
    loc = {"index": index}
    if tab:
        loc["tabId"] = tab
    return loc


def span(start, end, tab):
    rng = {"startIndex": start, "endIndex": end}
    if tab:
        rng["tabId"] = tab
    return rng


def first_index(node, key=""):
    """The document index a request targets, or None when it has none.

    Only an index inside a Location or a Range is a document offset. Other
    fields are called "index" too – TabProperties.index is a tab's position
    among its siblings – and reading one of those as a position would warn
    about an ordering that does not exist.
    """
    if isinstance(node, dict):
        if "ocation" in key and isinstance(node.get("index"), int):
            return node["index"]
        if "ange" in key and isinstance(node.get("startIndex"), int):
            return node["startIndex"]
        for name, value in node.items():
            found = first_index(value, name)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = first_index(value, key)
            if found is not None:
                return found
    return None


def warn_index_order(requests):
    """Flag a batch whose later requests sit at higher indices than earlier ones.

    Requests apply in order, so an earlier edit moves the text a later one aimed
    at. Back-to-front order is immune by construction; any other order had to do
    the arithmetic itself, which is worth a second look.
    """
    idx = [i for i in (first_index(r) for r in requests) if i is not None]
    late = sum(1 for n, i in enumerate(idx) if any(j > i for j in idx[n + 1:]))
    if not late:
        return
    print(
        f"WARNING: {late} request(s) are followed by one at a higher index "
        f"(indices in order: {idx}). Requests apply in sequence and each edit shifts "
        f"everything after it, so the later ones land off by whatever the earlier ones "
        f"added or removed. Order them back to front – highest index first – unless "
        f"these already allow for the shift.",
        file=sys.stderr,
    )


def paragraphs_in(content):
    """Every paragraph of a body or a footnote, header or footer, table cells included.

    Each as (startIndex, endIndex, pieces), a piece being one element's (text
    as `get` shows it, startIndex, whether it is a text run) – what text_in()
    cuts a comment's range out of. The paragraph's own newline is left off its
    last piece.
    """
    found = []
    for el in each_paragraph(content):
        pieces = [(OBJECT if any(kind in e for kind in API_OBJECTS) else element_text(e),
                   e.get("startIndex", 0), "textRun" in e)
                  for e in el["paragraph"].get("elements", [])]
        if pieces and pieces[-1][2] and pieces[-1][0].endswith("\n"):
            pieces[-1] = (pieces[-1][0][:-1], pieces[-1][1], True)
        found.append((el.get("startIndex", 0), el.get("endIndex", 0), pieces))
    return found


def text_in(paragraphs, start, end):
    """The text `paragraphs` hold over [start, end), a paragraph break read as a newline.

    The indices count UTF-16 units, so a text run is cut in those.
    """
    out = []
    for p_start, p_end, pieces in paragraphs:
        if p_end <= start or p_start >= end:
            continue
        for text, at, is_text in pieces:
            if is_text:
                units = text.encode("utf-16-le")
                lo, hi = max(start - at, 0), min(end - at, len(units) // 2)
                if hi > lo:
                    out.append(units[2 * lo:2 * hi].decode("utf-16-le", "replace"))
            elif start <= at < end:
                out.append(text)
        if start <= p_end - 1 < end:
            out.append("\n")
    return "".join(out)


def place_doc_comments(doc):
    """Every thread of a document read, with the tab, index range and text it is on.

    `doc` is the read, tab content and threads included. `placement` says what
    its anchor gave:
      text     on text – `start` and `end` span it, `ranges` lists each piece
               should an anchor have several, `passage` is the text there now,
               and `segment` names the footnote, header or footer it is in, its
               indices then counted there rather than in the body (a footnote
               measured)
      deleted  its text was deleted, which drops the anchor from every tab
               (measured)
      none     no anchor – a comment on the file, not on its text
    """
    anchors = {}

    def walk(tabs):
        for tab in tabs or []:
            props, doc_tab = tab.get("tabProperties", {}), tab.get("documentTab", {})
            for anchor_id, anchor in (doc_tab.get("commentAnchors") or {}).items():
                anchors[anchor_id] = (props.get("tabId", ""), props.get("title", ""), doc_tab,
                                      anchor.get("ranges") or [])
            walk(tab.get("childTabs"))

    walk(doc.get("tabs"))
    # Each body or segment is taken apart once, however many threads are in it.
    paragraphs = {}
    placed = []
    for t in doc.get("comments") or []:
        tab_id = tab = start = end = passage = segment = None
        found = anchors.get(t.get("anchorId"))
        pieces = [r for r in (found[3] if found else [])
                  if r.get("endIndex", 0) > r.get("startIndex", 0)]
        ranges = sorted([r.get("startIndex", 0), r.get("endIndex", 0)] for r in pieces)
        if not t.get("anchorId"):
            placement = "none"
        elif not ranges:
            placement = "deleted"
        else:
            placement, (tab_id, tab, doc_tab) = "text", found[:3]
            # Sorted by start, the last piece need not reach furthest when pieces overlap.
            start, end = ranges[0][0], max(e for _, e in ranges)
            segment_id = next((r["segmentId"] for r in pieces if r.get("segmentId")), None)
            content = (doc_tab.get("body") or {}).get("content")
            if segment_id:
                kind = next((k for k in ("footnotes", "headers", "footers")
                             if segment_id in (doc_tab.get(k) or {})), "segments")
                segment = f"{kind[:-1]} {segment_id}"
                content = (doc_tab.get(kind) or {}).get(segment_id, {}).get("content")
            key = (tab_id, segment_id)
            if key not in paragraphs:
                paragraphs[key] = paragraphs_in(content)
            passage = " … ".join(text_in(paragraphs[key], s, e) for s, e in ranges)
        placed.append({"id": t.get("commentId"), "tab": tab, "tab_id": tab_id, "start": start,
                       "end": end, "ranges": ranges, "segment": segment, "placement": placement,
                       "passage": passage, **gcomments.record(t)})
    return gcomments.newest_first(placed)


def comment_lines(c):
    """One thread as the `comments` command prints it."""
    at = f"{c['tab']!r} (--tab={c['tab_id']}) " if c["tab_id"] else ""
    where = {"text": at + (f"{c['segment']} " if c["segment"] else "")
             + " ".join(f"[{s}, {e})" for s, e in c["ranges"]),
             "deleted": "(its text was deleted)",
             "none": "(no text – a comment on the file)"}[c["placement"]]
    if c["passage"] is not None:
        # Google trims the quote, not the range (measured), so whitespace is no change.
        # A quote over several pieces was never measured, so it is not compared.
        changed = (len(c["ranges"]) == 1 and c["quoted"]
                   and c["quoted"].strip() != c["passage"].strip())
        remark = f"on {c['passage']!r}" + (f", made on {c['quoted']!r}" if changed else "")
    else:
        remark = f"made on {c['quoted']!r}" if c["quoted"] else ""
    return gcomments.thread_lines(where, c, remark)


class Document(gcomments.Threads):
    """The commands as methods, so they can be used without a subprocess.

    Every guard the CLI applies applies here – the retry, the tab resolution,
    the index arithmetic described above – because the commands are these
    methods with argument parsing and printing wrapped around them.

        from gdocs import Document
        doc = Document("https://docs.google.com/document/d/…/edit")
        doc.append("Text")
        doc.replace("alt", "neu")

    Methods return data and raise ToolError on a refusal; nothing here prints
    or exits. `tab` scopes every call to one tab, as --tab does. `suggest`
    makes every edit a suggestion, as --suggest does, and Google refuses a
    request it cannot suggest rather than applying it as an edit (measured);
    settling a suggestion or writing a comment still goes out plain.
    """

    def __init__(self, doc, service=None, tab="", dry=False, suggest=False):
        self.id = doc_id(doc)
        if not self.id:
            raise ToolError("no document id given – pass a docs.google.com URL or a bare id")
        self.service = service or api()
        self.tab = tab
        self.dry = dry
        self.suggest = suggest

    def _update(self, requests):
        """One documents.batchUpdate, sent as a suggestion when this Document suggests.

        A request that settles a suggestion goes out only for one still open. Google
        takes a second settle without an error and rewrites the record: a rejected
        one accepted turns ACCEPTED though its text stays gone, an accepted one
        withdrawn drops out of the list (both measured). One small read decides it.
        """
        self._require_open(requests)
        body = {"requests": requests}
        # A thread or a settle is no edit to propose, so a write of nothing else goes out
        # plain even from a suggesting Document – accept() on one has to accept.
        if self.suggest and not all(next(iter(r), None) in NEVER_SUGGESTED for r in requests):
            body["writeControl"] = {"writeMode": "SUGGEST"}
        return send(self.service.batchUpdate(documentId=self.id, body=body), self.dry)

    def api(self):
        """The service this drives, for anything these methods do not cover.

        Same object as the module-level api(), reached from an instance –
        `doc.api()` is the obvious guess, and guessing wrong costs a call.
        """
        return self.service

    def raw(self):
        """The whole document, tab content included."""
        return self.service.get(documentId=self.id, includeTabsContent=True).execute()

    def tabs(self):
        """[(tabId, title, content)] over the whole tab tree."""
        return tabs_of(self.raw())

    def content(self):
        """The structural elements of the selected tab."""
        return pick_tab(self.raw(), self.tab)[2]

    def text(self, marked=False):
        """The selected tab's text, tables and TOCs followed.

        Plain by default, pending suggestions included as if accepted – the text
        this method has always returned. `marked=True` gives it as `get` prints
        it, with {++inserted++} and {--deleted--} around each pending suggestion.
        """
        return text_of(self.content(), marked)

    def end(self):
        """The index just past the final newline of the selected tab."""
        return end_index(self.content())

    def append(self, text):
        """Add text at the end of the selected tab, returning [start, end)."""
        return self.insert(max(self.end() - 1, 1), text)

    def insert(self, at, text):
        self._update([{"insertText": {"location": location(at, self.tab), "text": text}}])
        return at, at + utf16_len(text)

    def replace(self, find, new):
        """Replace every occurrence – across ALL tabs unless one is selected."""
        req = {"replaceAllText": {
            "containsText": {"text": find, "matchCase": True},
            "replaceText": new,
        }}
        if self.tab:
            req["replaceAllText"]["tabsCriteria"] = {"tabIds": [self.tab]}
        result = self._update([req])
        return (result.get("replies") or [{}])[0].get(
            "replaceAllText", {}).get("occurrencesChanged", 0)

    def delete(self, start, end):
        self._update([{"deleteContentRange": {"range": span(start, end, self.tab)}}])

    def style(self, start, end, named):
        """Set a paragraph's named style – TITLE, HEADING_1 … NORMAL_TEXT."""
        self._update([{"updateParagraphStyle": {
            "range": span(start, end, self.tab),
            "paragraphStyle": {"namedStyleType": named},
            "fields": "namedStyleType",
        }}])

    def format(self, start, end, style):
        """Set text style – only the keys given, everything else untouched."""
        if not isinstance(style, dict) or not style:
            raise ToolError("format: expected a non-empty style object, e.g. "
                            "'{\"bold\":true}' – an empty one would have to reset "
                            "every style to be meaningful")
        self._update([{"updateTextStyle": {
            "range": span(start, end, self.tab),
            "textStyle": style,
            # Named keys only: anything absent keeps whatever it had.
            "fields": ",".join(style),
        }}])
        return list(style)

    def batch(self, requests):
        """Raw documents.batchUpdate – warns on rising indices, as the CLI does."""
        warn_index_order(requests)
        return self._update(requests).get("replies", [])

    def accept(self, *ids):
        """Accept pending suggestions by id – `index` gives them – returning how many."""
        return self._settle("acceptSuggestion", ids)

    def reject(self, *ids):
        """Reject pending suggestions by id, returning how many."""
        return self._settle("rejectSuggestion", ids)

    def withdraw(self, *ids):
        """Withdraw pending suggestions of your own by id, leaving no trace, returning how many."""
        return self._settle("deleteSuggestion", ids)

    def _settle(self, kind, ids):
        if not ids:
            raise ToolError("expected at least one suggestion id – `index` lists them")
        self._update([{kind: {"suggestionId": i}} for i in ids])
        return len(ids)

    def _require_open(self, requests):
        """Refuse settling any suggestion that is not open, naming what each one is."""
        wanted = [r[k]["suggestionId"] for r in requests if isinstance(r, dict)
                  for k in SETTLING if isinstance(r.get(k), dict) and "suggestionId" in r[k]]
        if not wanted:
            return
        # The status is read once, before the write, so a second settle of the same id in it
        # would reach a suggestion the first had already settled.
        twice = sorted({i for i in wanted if wanted.count(i) > 1})
        if twice:
            raise ToolError(f"{', '.join(twice)} would be settled twice in one write – the second "
                            f"would rewrite the record of the first, so settle each id once")
        found = self._thread_read("suggestions(suggestionId,status)").get("suggestions") or []
        status = {s.get("suggestionId"): s.get("status") for s in found}
        closed = [f"{i} is {status[i]}" if i in status else f"{i} is not on this document"
                  for i in wanted if status.get(i) != "OPEN"]
        if closed:
            raise ToolError(
                f"only an open suggestion can be settled: {'; '.join(closed)}. Google would take "
                f"it without an error and rewrite its record – `index` lists the open ones")

    def comments(self):
        """Every comment thread, open and resolved, with its tab, index range and text.

        One read of the whole document, every tab at once, whatever `tab` this
        Document was given. See place_doc_comments() for what each placement
        means.
        """
        return place_doc_comments(self._thread_read())

    def comment(self, start, end, text):
        """Start a thread on [start, end) of the selected tab.

        Returns it in the shape `comments` lists, with the text Google says it
        landed on – the tab's title unread, so None. An empty range is refused.
        One write.
        """
        if not (text or "").strip():
            raise ToolError("comment: the text is empty")
        if end <= start:
            raise ToolError(f"comment: [{start}, {end}) is empty – Google widens that to the word "
                            f"around it, measured, so name the range the thread is on")
        thread = gcomments.first_response(self.batch([{"insertComment": {
            "range": span(start, end, self.tab), "content": text}}]),
            "insertComment", "commentThread")
        made = gcomments.record(thread)
        return {"id": thread.get("commentId"), "tab": None, "tab_id": self.tab or None,
                "start": start, "end": end, "ranges": [[start, end]], "segment": None,
                "placement": "text",
                "passage": made["quoted"], **made}

    def versions(self):
        """The version history, names included – one read over OAuth, any platform."""
        return gversions.listing(gversions.oauth_session(), gversions.DOCS, self.id)

    def export(self):
        """The selected tab as the PDF the editor would download – the bytes, as
        `Client.export()` gives a spreadsheet's. export_tab() adds the tab's title.
        """
        return self.export_tab()[1]

    def export_tab(self):
        """(the selected tab's title, its PDF).

        The tab is checked here first: Google exports an id that names no tab as the first
        tab, without an error (measured). One read, one download – which waits out an
        HTTP 429 and says so on stderr.
        """
        if not set(DRIVE_SCOPES) & set(token_data().get("scopes") or []):
            require_scope(DRIVE_SCOPES[0], "Drive")
        tab_id, title, _ = pick_tab(self.raw(), self.tab)
        return title, gexport.download(EXPORT_URL, {"id": self.id, "exportFormat": "pdf",
                                                    "tab": tab_id})

    def name_version(self, label, rev=None):
        """Name the current version (or `rev`), or clear the name `rev` names with "".

        macOS + Chrome only, since the editor's naming has no API – see
        gversions.set_name() and gchrome.py.
        """
        return gversions.set_name(gversions.DOCS, self.id, label, rev, self.dry)

    def _thread_read(self, fields=None):
        """The document read with its threads, every tab's content unless `fields` narrows it."""
        # Comments come only with inline suggestions requested too – the API
        # refuses them otherwise, measured – and Google's reference asks for the
        # tabs' content as well.
        return gcomments.including_comments(self.service.get(
            documentId=self.id, includeTabsContent=True, suggestionsViewMode="SUGGESTIONS_INLINE",
            **({"fields": fields} if fields else {}))).execute()


def create(title, service=None, dry=False):
    """Create a document in the token account's Drive, returning its URL."""
    doc = send((service or api()).create(body={"title": title}), dry)
    return DOC_URL.format(doc["documentId"])


def dispatch():
    values, flags, argv = split_flags(sys.argv, ("tab", "rev", "into"),
                                      ("--dry-run", "--json", "--all", "--suggest"))
    if values["tab"] == "":
        # An unset shell variable expands to nothing, and silently writing to
        # the first tab is the wrong answer to --tab=$TAB
        raise ToolError("--tab= is empty – drop it for the first tab, or pass an id from "
                        "`gdocs info`")
    tab, dry = values["tab"] or "", "--dry-run" in flags

    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)

    cmd = argv[1]
    if tab and cmd in ("whoami", "create"):
        # Swallowing it would suggest the tab was honoured. `create` in particular
        # looks like it might place content, and it cannot.
        raise ToolError(f"--tab= does not apply to `{cmd}` – it names a tab inside a "
                        f"document that already exists")
    if tab and cmd in gdrive.COMMANDS:
        raise ToolError(f"--tab= does not apply to `{cmd}` – it acts on the whole file")
    if values["into"] is not None and cmd != "copy":
        raise ToolError("--into= applies to `copy`")
    if values["into"] == "":
        # An unset shell variable expands to nothing, and a copy beside the original
        # is the wrong answer to --into=$FOLDER
        raise ToolError("--into= is empty – drop it to copy beside the original")
    if tab and cmd in gcomments.COMMANDS:
        raise ToolError(f"--tab= does not apply to `{cmd}` – a thread belongs to the whole "
                        f"document, and `comments` names the tab each one is in")
    if tab and cmd in SETTLE_COMMANDS:
        raise ToolError(f"--tab= does not apply to `{cmd}` – a suggestion's id is the whole "
                        f"document's, whichever tab its text is in")
    if values["rev"] is not None and cmd == "export":
        raise ToolError("--rev= applies to `name-version` – exporting an older version is "
                        "measured for `gsheets export` alone")
    if tab and cmd in ("versions", "name-version"):
        raise ToolError(f"--tab= does not apply to `{cmd}` – a version is of the whole document")
    if values["rev"] is not None and cmd != "name-version":
        raise ToolError("--rev= applies to `name-version` – `versions` lists the revision ids")
    if "--json" in flags and cmd not in ("comments", "versions"):
        raise ToolError("--json applies to `comments` and `versions` – for the document, `json` "
                        "is its own command")
    if "--all" in flags and cmd != "comments":
        raise ToolError("--all applies to `comments`")
    if "--suggest" in flags and cmd not in SUGGESTABLE:
        # Swallowing it would leave the change made outright where a suggestion was asked
        # for. A suggested style shows in neither `get` nor `index`, so style and format
        # take it only through `batch`, knowingly.
        raise ToolError(f"--suggest applies to {', '.join(f'`{c}`' for c in SUGGESTABLE)} – the "
                        f"commands that write text, whose suggestions `get` and `index` show")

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
    needed = {"append": 1, "insert": 2, "replace": 2, "delete": 2,
              "style": 3, "format": 3, "batch": 1, "comment": 3, "name-version": 1, "export": 1,
              **dict.fromkeys(SETTLE_COMMANDS, 1), **gcomments.NEEDED,
              **gdrive.NEEDED}.get(cmd, 0)
    if len(args) < needed:
        raise ToolError(f"{cmd}: expected {needed} argument(s) after <doc>, got "
                        f"{len(args)} – run `gdocs` for usage")

    if cmd in gdrive.COMMANDS:
        gdrive.run_command(cmd, argv[2], args, values["into"], dry, "gdocs")
        return

    if cmd == "create":
        print(create(argv[2], dry=dry))
        # stderr, so `gdocs create … | read url` cannot pick up this line
        print(f"created in the Drive of {account() or 'unknown account – see gdocs whoami'}",
              file=sys.stderr)
        return

    doc = Document(argv[2], tab=tab, dry=dry, suggest="--suggest" in flags)
    suggested = " – suggested, pending its acceptance" if doc.suggest else ""

    if cmd == "info":
        raw = doc.raw()
        print(raw.get("title", "?"))
        for tab_id, title, content in tabs_of(raw):
            label = f"{title!r}  tabId={tab_id}" if tab_id else "(no tabs)"
            print(f"  {label}  end index={end_index(content)}")
            for el in content:
                style = named_style(el)
                if style == "TITLE" or style.startswith("HEADING"):
                    print(f"    {el.get('startIndex', 0):>6}  {style:<11} "
                          f"{text_of([el], marked=True).strip()[:60]}")
        print(f"  read as {account() or 'unknown account'}")

    elif cmd == "get":
        content = doc.content()
        sys.stdout.write(text_of(content, marked=True))
        pending = {i for *_, ids in suggestions_in(content) for i in ids}
        if pending:
            print(f"# {len(pending)} pending suggestion(s), marked {{++inserted++}} and "
                  f"{{--deleted--}}, a suggested paragraph break as ¶ – `index` gives their "
                  f"ranges and ids", file=sys.stderr)

    elif cmd == "index":
        content = doc.content()
        for el in content:
            kind = next((k for k in ("paragraph", "table", "tableOfContents", "sectionBreak")
                         if k in el), "?")
            style = named_style(el)
            tag = style if style and style != "NORMAL_TEXT" else kind
            body = text_of([el])
            # the … matters: a silent cut invites comparing against a full text
            shown = body[:70] + "…" if len(body) > 70 else body
            print(f"{el.get('startIndex', 0):>6} {el.get('endIndex', 0):>6}  {tag:<14} "
                  f"{shown!r}")
            # The text above keeps every pending suggestion unmarked, since the indices
            # count it all. A row each says which part is only suggested.
            for start, end, sign, text, ids in suggestions_in([el]):
                shown = text[:70] + "…" if len(text) > 70 else text
                print(f"{start:>6} {end:>6}    {'suggested ' + sign:<12} {shown!r}  "
                      f"{', '.join(ids)}")
        print(f"# end index {end_index(content)}, so insert at "
              f"{max(end_index(content) - 1, 1)} at the latest", file=sys.stderr)

    elif cmd == "json":
        print(json.dumps(doc.raw(), ensure_ascii=False))

    elif cmd in ("append", "insert"):
        if cmd == "append":
            start, end = doc.append(args[0])
        else:
            start, end = doc.insert(as_int(args[0], "insert"), args[1])
        print(f"{cmd}: {end - start} chars at [{start}, {end}){suggested}")

    elif cmd == "replace":
        print(f"replace: {doc.replace(args[0], args[1])} occurrence(s){suggested}")

    elif cmd == "delete":
        start, end = as_int(args[0], "delete"), as_int(args[1], "delete")
        doc.delete(start, end)
        print(f"deleted [{start}, {end}){suggested}")

    elif cmd == "style":
        start, end = as_int(args[0], "style"), as_int(args[1], "style")
        doc.style(start, end, args[2])
        print(f"styled [{start}, {end}) as {args[2]}")

    elif cmd == "format":
        start, end = as_int(args[0], "format"), as_int(args[1], "format")
        keys = doc.format(start, end, load_json(args[2], "format"))
        print(f"formatted [{start}, {end}): {', '.join(keys)}")

    elif cmd == "batch":
        print(json.dumps(doc.batch(load_json(args[0], "batch")), ensure_ascii=False))

    elif cmd in SETTLE_COMMANDS:
        print(f"{SETTLE_COMMANDS[cmd]} {getattr(doc, cmd)(*args)} suggestion(s)")

    elif cmd == "comment":
        start, end = as_int(args[0], "comment"), as_int(args[1], "comment")
        made = doc.comment(start, end, " ".join(args[2:]))
        print(f"commented on [{start}, {end})  id={made['id']}"
              + (f"  on {made['quoted']!r}" if made["quoted"] else ""))

    elif cmd == "versions":
        gversions.print_versions(doc.versions(), "--json" in flags)

    elif cmd == "export":
        gexport.kind_of(args[0])
        title, data = doc.export_tab()
        gexport.save(f"tab {title!r}", args[0], data)

    elif cmd == "name-version":
        line, warning = gversions.outcome(
            gversions.DOCS, *doc.name_version(" ".join(args), rev=values["rev"]))
        print(line)
        if warning:
            print(warning, file=sys.stderr)

    elif cmd in gcomments.COMMANDS:
        gcomments.run_command(cmd, doc, args, flags, comment_lines)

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
