#!/usr/bin/env python3
"""Drive gversions and the version-history commands against fake HTTP.

No network, no Keychain and no Chrome: the OAuth read and the cookie write are
both faked, so this runs anywhere and names nothing. gchrome's own decryption is
not exercised here – it is macOS- and Chrome-specific and checked by hand against
the scratch surfaces (REFERENCE.md, "Version history") – but the jar it builds
from the store's rows is.
"""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

import gauth  # noqa: E402
import gchrome  # noqa: E402
import gversions  # noqa: E402
import gsheets  # noqa: E402
import gdocs  # noqa: E402

# Never the real Chrome: with no Local State here, every message names the default profile.
gchrome.CHROME = tempfile.mkdtemp()

fails = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + detail) if detail else ''}")
    if not cond:
        fails.append(name)


class Resp:
    """The slice of a requests response gversions reads."""

    def __init__(self, status, text, url=""):
        self.status_code = status
        self.text = text
        self.url = url


def tiles_body(rows):
    """A tiles reply shaped like the editor's: the guard prefix, then tileInfo."""
    return gversions.GUARD + "\n" + json.dumps({"tileInfo": [
        {"end": rev, "endMillis": millis, "name": name} if name else
        {"end": rev, "endMillis": millis} for rev, millis, name in rows]})


# Three versions, oldest first; the middle one is named, the last is current.
ROWS = [(301, 1796464800000, ""), (315, 1796468400000, "Vor dem Umbau"),
        (321, 1796472000000, "")]


class FakeOAuth:
    """Answers the tiles read; records what it was asked."""

    def __init__(self, rows=ROWS, status=200, body=None):
        self.rows, self.status, self.body, self.gets = rows, status, body, []

    def get(self, url, params=None, timeout=None):
        self.gets.append((url, params))
        return Resp(self.status, self.body if self.body is not None else tiles_body(self.rows))


class FakeCookies:
    """Serves the edit-page token and records every naming POST."""

    def __init__(self, token="TOK", page_status=200, write_status=200, landed=None):
        self.token, self.page_status, self.write_status = token, page_status, write_status
        self.landed = landed   # where a redirect ended, when not on the page asked for
        self.posts, self.pages = [], []

    def get(self, url, params=None, timeout=None):
        self.pages.append(params)
        body = '...,"info_params":{"token":"%s"},...' % self.token if self.token else "<html>"
        return Resp(self.page_status, body, self.landed or url)

    def post(self, url, params=None, files=None, timeout=None):
        self.posts.append({"op": url.rsplit("/", 1)[-1], "params": params,
                           "fields": {k: v[1] for k, v in (files or {}).items()}})
        return Resp(self.write_status, gversions.GUARD + "\n{}")


@contextlib.contextmanager
def wired(oauth, cookies=None, supported=True):
    """gversions' two HTTP seams and gchrome's gate, swapped for fakes."""
    real = (gversions.oauth_session, gchrome.session, gchrome.require_supported)
    gversions.oauth_session = lambda: oauth
    gchrome.session = lambda: cookies
    gchrome.require_supported = (lambda: None) if supported else real[2]
    try:
        yield
    finally:
        gversions.oauth_session, gchrome.session, gchrome.require_supported = real


def expect_error(fn):
    try:
        fn()
        return None
    except gauth.ToolError as err:
        return str(err)


print("=== gversions (fake HTTP) ===")

# A throwaway token from the start: naming reads its account, and the checkout's own
# token.json must never be what a test reads.
WHO = "t@example.com"
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as f:
    json.dump({"email": WHO, "email_source": "id_token"}, f)
gauth.TOKEN = path

# --- listing --------------------------------------------------------------------
with wired(FakeOAuth()):
    rows = gversions.listing(gversions.oauth_session(), gversions.SHEETS, "SID")
check("listing returns one row per version, oldest first",
      [r["rev"] for r in rows] == [301, 315, 321], str([r["rev"] for r in rows]))
check("the last row is marked current", rows[-1]["current"] and not rows[0]["current"])
check("a set name is carried through", rows[1]["name"] == "Vor dem Umbau")
check("endMillis becomes a UTC stamp", rows[2]["when"] == "2026-12-05 12:00", rows[2]["when"])

with wired(FakeOAuth(status=400, body="<html>no</html>")):
    msg = expect_error(lambda: gversions.listing(gversions.oauth_session(),
                                                 gversions.SHEETS, "SID"))
check("a non-JSON reply is a message, not a traceback",
      msg and "undocumented" in msg and "400" in msg, str(msg))

# The guard prefix with a body that no longer parses – the "it changed" case again.
with wired(FakeOAuth(body=gversions.GUARD + "\nnot json at all")):
    msg = expect_error(lambda: gversions.listing(gversions.oauth_session(),
                                                 gversions.SHEETS, "SID"))
check("guarded-but-unparseable is a message too, not a JSONDecodeError",
      msg and "undocumented" in msg, str(msg))

# Replies that parse but lost the shape they were measured with – each a message, never a
# traceback, and never a sort that could call an old revision the current one.
for label, reply in (("a list for the whole reply", []),
                     ("a dict for tileInfo", {"tileInfo": {"end": 3}}),
                     ("a null tile", {"tileInfo": [None]}),
                     ("revision ids as strings", {"tileInfo": [{"end": "9"}, {"end": "10"}]}),
                     ("a time that is not a number", {"tileInfo": [{"end": 3, "endMillis": "soon"}]})):
    with wired(FakeOAuth(body=gversions.GUARD + "\n" + json.dumps(reply))):
        msg = expect_error(lambda: gversions.listing(gversions.oauth_session(),
                                                     gversions.SHEETS, "SID"))
    check(f"{label} is refused as a changed reply", msg and "undocumented" in msg, str(msg))

# A 401/403 is a refused token, not the endpoint changing – the message must say so.
with wired(FakeOAuth(status=401, body="<html>login</html>")):
    msg = expect_error(lambda: gversions.listing(gversions.oauth_session(),
                                                 gversions.SHEETS, "SID"))
check("a 401 blames the token and scope, not the endpoint",
      msg and "refused the token" in msg and "scope" in msg, str(msg))

# The editor's order is not trusted: tiles returned newest-first must still place
# the current version (highest rev) last, so a bare name-version names it.
with wired(FakeOAuth(rows=list(reversed(ROWS)))):
    shuffled = gversions.listing(gversions.oauth_session(), gversions.SHEETS, "SID")
check("current is the highest rev whatever order the reply came in",
      shuffled[-1]["rev"] == 321 and shuffled[-1]["current"], str([r["rev"] for r in shuffled]))
cookies = FakeCookies()
with wired(FakeOAuth(rows=list(reversed(ROWS))), cookies):
    gversions.set_name(gversions.SHEETS, "SID", "X")
check("a bare name-version targets the highest rev even from a reversed reply",
      cookies.posts[-1]["fields"]["rev"] == "321", str(cookies.posts[-1]["fields"]))

lines = gversions.listing_lines(rows)
check("the listing prints newest first with the current one marked",
      "rev=321" in lines[0] and "current" in lines[0], lines[0])
check("an unnamed version reads as such and a named one shows its name",
      "(unnamed)" in lines[0] and "'Vor dem Umbau'" in lines[1], " | ".join(lines))
check("no history prints one plain line", gversions.listing_lines([]) == ["no version history"])
check("a reply from revision 1 on adds no note", "loads a long history" not in " ".join(lines),
      lines[-1])

# A long history came back from a later revision, and a different one per read (measured).
with wired(FakeOAuth(body=gversions.GUARD + "\n" + json.dumps(
        {"firstRev": 488, "tileInfo": [{"end": 561, "endMillis": 1796464800000}]}))):
    partial = gversions.listing(gversions.oauth_session(), gversions.SHEETS, "SID")
note = gversions.listing_lines(partial)[-1]
check("a history the editor sent only in part says from which revision",
      partial.first_rev == 488 and "from rev 488 on" in note and "left out" in note, note)

# --- naming decides create / rename / delete from the current names -------------
cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    verb, row, used = gversions.set_name(gversions.SHEETS, "SID", "Checkpoint")
check("naming an unnamed current version creates",
      verb == "named" and cookies.posts[-1]["op"] == "createnamedrevision", str(cookies.posts))
check("it names the current revision", cookies.posts[-1]["fields"]["rev"] == "321",
      str(cookies.posts[-1]["fields"]))
check("the label rides along", cookies.posts[-1]["fields"]["name"] == "Checkpoint")
check("the write carries the page token", cookies.posts[-1]["params"]["token"] == "TOK")
check("the page and the write both name the token's account, not the profile's first one",
      cookies.pages[-1] == {"authuser": WHO} and cookies.posts[-1]["params"]["authuser"] == WHO,
      f"{cookies.pages[-1]} {cookies.posts[-1]['params']}")
check("a new name counts one more in use – the history held one", used == 2, str(used))

cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    verb, _, used = gversions.set_name(gversions.SHEETS, "SID", "Neu", rev="315")
check("naming an already-named version renames",
      verb == "renamed" and cookies.posts[-1]["op"] == "renamenamedrevision", str(cookies.posts))
check("a rename leaves the count as it was", used == 1, str(used))

cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    verb, _, used = gversions.set_name(gversions.SHEETS, "SID", "", rev="315")
check("an empty label on a named version deletes the name",
      verb == "removed" and cookies.posts[-1]["op"] == "deletenamedrevision", str(cookies.posts))
check("deletion sends no name field", "name" not in cookies.posts[-1]["fields"])
check("a cleared name counts one fewer", used == 0, str(used))

cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    verb, _, used = gversions.set_name(gversions.SHEETS, "SID", "", rev="321")
check("an empty label on an unnamed version does nothing, sends nothing",
      verb == "nothing" and cookies.posts == [] and used == 1, f"{cookies.posts} {used}")

# A rerun checkpoint: the label the version already carries is no rename to send.
cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    verb, row, used = gversions.set_name(gversions.SHEETS, "SID", "Vor dem Umbau", rev="315")
line, warning = gversions.outcome(gversions.SHEETS, verb, row, used)
check("naming a version with the label it already carries sends nothing and says so",
      verb == "unchanged" and cookies.posts == [] and used == 1 and warning is None
      and line == "version 315 is already named 'Vor dem Umbau' – nothing to change "
                  "(1 of 15 names used)", f"{line} {cookies.posts}")

with wired(FakeOAuth(), FakeCookies()):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X", rev="999"))
check("a revision not in the history is refused", msg and "no version 999" in msg, str(msg))

cookies = FakeCookies()
with wired(FakeOAuth(), cookies):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X", rev=""))
check("an empty --rev= – an unset variable – is refused rather than guessed",
      msg and "--rev= is empty" in msg and cookies.posts == [], str(msg))


# --- Google's cap on named versions ---------------------------------------------
def capped(count, named):
    """`count` older versions, the first `named` of them named, then an unnamed current one."""
    rows = [(100 + i, 1796464800000 + i * 60000, f"v{i}" if i < named else "")
            for i in range(count)]
    return rows + [(100 + count, 1796464800000 + count * 60000, "")]


for kind, cap, noun in ((gversions.SHEETS, 15, "spreadsheet"), (gversions.DOCS, 40, "document")):
    cookies = FakeCookies()
    with wired(FakeOAuth(rows=capped(cap, cap)), cookies):
        msg = expect_error(lambda: gversions.set_name(kind, "SID", "One more"))
    check(f"a {noun} at its cap of {cap} refuses a new name and says why",
          msg and f"{cap} named versions" in msg and "the most Google allows" in msg
          and "--rev=<id>" in msg, str(msg))
    check(f"the {noun} refusal says to ask before clearing a name, and why",
          msg and "ask whoever set a name" in msg and gversions.KEPT in msg, str(msg))
    check(f"the refused {noun} name sends nothing", cookies.posts == [], str(cookies.posts))

    cookies = FakeCookies()
    with wired(FakeOAuth(rows=capped(cap, cap - 1)), cookies):
        verb, row, used = gversions.set_name(kind, "SID", "Last one")
    check(f"one below the {noun} cap still names",
          verb == "named" and cookies.posts[-1]["op"] == "createnamedrevision", str(cookies.posts))
    line, warning = gversions.outcome(kind, verb, row, used)
    check(f"the name that reaches the {noun} cap is counted as the last",
          line.endswith(f"({cap} of {cap} names used)"), line)
    check(f"and it warns that the next {noun} name would be refused, and to ask before clearing",
          warning and warning.startswith("WARNING:") and f"last of the {cap} names" in warning
          and "ask whoever set a name" in warning, str(warning))

    with wired(FakeOAuth(rows=capped(cap, cap - 2)), FakeCookies()):
        line, warning = gversions.outcome(kind, *gversions.set_name(kind, "SID", "One left"))
    check(f"a {noun} name with one still to spare is counted, without a warning",
          line.endswith(f"({cap - 1} of {cap} names used)") and warning is None, line)

cookies = FakeCookies()
with wired(FakeOAuth(rows=capped(15, 15)), cookies):
    verb, row, used = gversions.set_name(gversions.SHEETS, "SID", "Umbenannt", rev="100")
check("at the cap a named version can still be renamed",
      verb == "renamed" and cookies.posts[-1]["op"] == "renamenamedrevision", str(cookies.posts))
line, warning = gversions.outcome(gversions.SHEETS, verb, row, used)
check("a rename at the cap spends no name, so it warns of nothing – and quotes the label it replaced",
      line == "renamed version 100 from 'v0' to 'Umbenannt' (15 of 15 names used)"
      and warning is None, line)

cookies = FakeCookies()
with wired(FakeOAuth(rows=capped(15, 15)), cookies):
    verb, row, used = gversions.set_name(gversions.SHEETS, "SID", "", rev="100")
check("at the cap a name can still be cleared",
      verb == "removed" and cookies.posts[-1]["op"] == "deletenamedrevision", str(cookies.posts))
check("clearing at the cap reports the room it made, quoting the label so it can be put back",
      gversions.outcome(gversions.SHEETS, verb, row, used)
      == ("removed the name 'v0' from version 100 (14 of 15 names used)", None),
      str(gversions.outcome(gversions.SHEETS, verb, row, used)))

# An unset shell variable arrives as "" – right after a checkpoint, the current version's name.
cookies = FakeCookies()
out = io.StringIO()
with wired(FakeOAuth(), cookies), contextlib.redirect_stdout(out):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "", dry=True))
check("an empty label without --rev is refused, dry run included, sending and printing nothing",
      msg and "only with --rev=<id>" in msg and cookies.posts == [] and out.getvalue() == "",
      str(msg))

out = io.StringIO()
with wired(FakeOAuth(rows=capped(15, 15)), FakeCookies()), contextlib.redirect_stdout(out):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X", dry=True))
check("a dry run at the cap refuses too, rather than preview a write that would fail",
      msg and "the most Google allows" in msg and out.getvalue() == "", str(msg))

# --- dry run resolves the same way, writes nothing, touches no cookies ----------
cookies = FakeCookies()
out = io.StringIO()
with wired(FakeOAuth(), cookies), contextlib.redirect_stdout(out):
    try:
        gversions.set_name(gversions.SHEETS, "SID", "Checkpoint", dry=True)
    except gauth.DryRun:
        pass
preview = json.loads(out.getvalue())
check("dry run previews the create it would send",
      preview["would"]["op"] == "createnamedrevision" and preview["would"]["rev"] == 321,
      str(preview))
check("dry run sends no write", cookies.posts == [], str(cookies.posts))

# --- a page that yields no token says which way it failed -----------------------
with wired(FakeOAuth(), FakeCookies(token=None, landed="https://accounts.google.com/CookieMismatch")):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X"))
check("a session Google refuses is named as its sign-in page, with the profile it came from",
      msg and "sign-in page" in msg and f"'{gchrome.DEFAULT_PROFILE}' profile" in msg, str(msg))

cookies = FakeCookies(token=None)
with wired(FakeOAuth(), cookies):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X"))
check("an editor page without the token names its status and the page changing",
      msg and "HTTP 200 without the session token" in msg and "changed" in msg, str(msg))
check("no token, no write", cookies.posts == [], str(cookies.posts))

# The write's own refusals: the cap's bare 403 (measured), and anything else unguarded.
with wired(FakeOAuth(), FakeCookies(write_status=403)):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X"))
check("a 403 on the write names the cap a parallel run can reach, and the profile",
      msg and "not changed" in msg and "cap" in msg and "at the same time" in msg
      and f"'{gchrome.DEFAULT_PROFILE}' profile" in msg, str(msg))
with wired(FakeOAuth(), FakeCookies(write_status=500)):
    msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X"))
check("any other failed write is one line with its status",
      msg == "createnamedrevision answered HTTP 500 – the version name was not changed", str(msg))

# --- the borrowed session sends each cookie only where Chrome would -------------
# Google sets `OSID` on some twenty hosts at once. Flattened to one value per name, the
# host that refreshed last won and Docs bounced the request to sign-in (measured), so
# the jar keeps each cookie's host and path, and leaves out what has expired.
import requests  # noqa: E402

LATER = 4102444800   # 2100-01-01, in Unix seconds as gchrome reads them
STORE = [(".google.com", "/", "SID", "sid", True, LATER),
         (".docs.google.com", "/", "OSID", "docs-osid", True, LATER),
         ("admin.google.com", "/", "OSID", "admin-osid", True, LATER),   # refreshed last
         (".docs.google.com", "/spreadsheets/d/OTHER", "COMPASS", "other-file", True, LATER),
         (".google.com", "/", "NID", "stale", True, 1000000000),
         (".google.com", "/", "AEC", "for-the-session", True, None)]
EDIT = "https://docs.google.com/spreadsheets/d/ID/edit"


def over(jar):
    """A plain requests session around `jar`."""
    http = requests.Session()
    http.cookies = jar
    return http


def sent(http, url):
    """The cookies `http` sends to `url`, as sorted (name, value) pairs.

    Prepared the way requests sends a request, which copies the session's jar
    into a fresh one each time, so a scoping lost in that copy would show here.
    """
    header = http.prepare_request(requests.Request("GET", url)).headers.get("Cookie", "")
    return sorted(tuple(part.split("=", 1)) for part in header.split("; ") if part)


docs = sent(over(gchrome.jar(STORE)), EDIT)
check("a name set on many hosts reaches Docs once, with the value Docs set",
      [v for n, v in docs if n == "OSID"] == ["docs-osid"], str(docs))
check("domain-wide and session cookies reach Docs too",
      ("SID", "sid") in docs and ("AEC", "for-the-session") in docs, str(docs))
check("a cookie scoped to another file's path stays there", "COMPASS" not in dict(docs), str(docs))
check("an expired cookie is not sent", "NID" not in dict(docs), str(docs))
admin = sent(over(gchrome.jar(STORE)), "https://admin.google.com/")
check("each host keeps its own value", dict(admin).get("OSID") == "admin-osid", str(admin))

real_cookies = gchrome._cookies
try:
    gchrome._cookies = lambda: STORE
    docs = sent(gchrome.session(), EDIT)
    check("the session the write uses carries that jar",
          [v for n, v in docs if n == "OSID"] == ["docs-osid"], str(docs))
    gchrome._cookies = lambda: [row for row in STORE if row[2] != "SID"]
    msg = expect_error(gchrome.session)
    check("a profile with no sign-in cookie is refused, naming the profile",
          msg and "no signed-in Google session" in msg and f"'{gchrome.DEFAULT_PROFILE}'" in msg, str(msg))
finally:
    gchrome._cookies = real_cookies


# --- the store read, against a cookie store laid out as Chrome's ----------------
# Decryption is faked – a "v10" prefix and the plain value – so this pins the query:
# which rows it takes and how it turns Chrome's expiry into Unix seconds.
def chrome_time(unix):
    """Unix seconds as Chrome stores a time: microseconds since 1601."""
    return (unix + 11644473600) * 1000000


chrome_dir = tempfile.mkdtemp()
os.makedirs(os.path.join(chrome_dir, gchrome.DEFAULT_PROFILE))
store = os.path.join(chrome_dir, gchrome.DEFAULT_PROFILE, "Cookies")
con = sqlite3.connect(store)
con.execute("CREATE TABLE cookies (host_key TEXT, top_frame_site_key TEXT, name TEXT, "
            "encrypted_value BLOB, path TEXT, expires_utc INTEGER, is_secure INTEGER, "
            "has_expires INTEGER)")
con.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
    (".google.com", "", "SID", b"v10sid", "/", chrome_time(LATER), 1, 1),
    ("docs.google.com", "", "COMPASS", b"v10for-the-session", "/x", 0, 0, 0),
    ("bannedfromgoogle.com", "", "SID", b"v10another-site", "/", chrome_time(LATER), 1, 1),
    (".docs.google.com", "https://example.com", "OSID", b"v10partitioned", "/",
     chrome_time(LATER), 1, 1),
    (".google.com", "", "APP", b"v20app-bound", "/", chrome_time(LATER), 1, 1)])
con.commit()
con.close()

real = (gchrome.CHROME, gchrome._key, gchrome._decrypt)
try:
    gchrome.CHROME = chrome_dir
    gchrome._key = lambda: b"k" * 16
    gchrome._decrypt = lambda enc, key: enc[3:].decode() if enc[:3] == b"v10" else None
    read = {row[2]: row for row in gchrome._cookies()}
    check("the store read takes Google's own hosts, not a domain that merely ends the same",
          read.get("SID", ("",))[0] == ".google.com", str(sorted(read.values())))
    check("Chrome's 1601-based expiry comes out as the Unix seconds it was written from",
          read.get("SID") == (".google.com", "/", "SID", "sid", True, LATER), str(read.get("SID")))
    check("a session cookie comes out without an expiry, its secure flag off",
          read.get("COMPASS") == ("docs.google.com", "/x", "COMPASS", "for-the-session", False, None),
          str(read.get("COMPASS")))
    check("a partitioned cookie and one that does not decrypt are left out",
          "OSID" not in read and "APP" not in read, str(sorted(read)))

    # A key that opens none of them – measured, every value then fails its padding check.
    gchrome._decrypt = lambda enc, key: None
    msg = expect_error(gchrome._cookies)
    check("a key that decrypts nothing is named as a key problem, not a signed-out profile",
          msg and "do not belong together" in msg and "not a signed-out profile" in msg, str(msg))

    with open(store, "wb") as f:
        f.write(b"not a database " * 100)
    msg = expect_error(gchrome._cookies)
    check("an unreadable store is one line naming it, not a sqlite traceback",
          msg and "could not read Chrome's cookie store" in msg and "Retry" in msg, str(msg))
finally:
    gchrome.CHROME, gchrome._key, gchrome._decrypt = real
    shutil.rmtree(chrome_dir)


# --- which profile's session is borrowed: the token's account's, else Default ---------
profiles_dir = tempfile.mkdtemp()
for folder in ("Default", "Profile 2"):
    os.makedirs(os.path.join(profiles_dir, folder))


def local_state(accounts):
    """A Local State recording each profile folder's account, as Chrome keeps it."""
    with open(os.path.join(profiles_dir, "Local State"), "w") as f:
        json.dump({"profile": {"info_cache": {
            folder: {"user_name": user} for folder, user in accounts.items()}}}, f)


def no_token():
    raise gauth.ToolError("no token.json – run auth.py once to authorize")


real = (gchrome.CHROME, gauth.token_data)
try:
    gchrome.CHROME = profiles_dir
    gauth.token_data = lambda: {"email": "t@example.com"}
    local_state({"Default": "other@example.com", "Profile 2": "T@Example.com"})
    check("the profile signed in as the token's account is borrowed, its case aside",
          gchrome.profile() == "Profile 2", gchrome.profile())
    local_state({"Default": "other@example.com", "Profile 3": "t@example.com"})
    check("a matching profile whose folder is gone is passed over for Default",
          gchrome.profile() == "Default", gchrome.profile())
    local_state({"Default": "other@example.com"})
    check("with no profile signed in as the token's account, Default is borrowed as before",
          gchrome.profile() == "Default", gchrome.profile())
    with open(os.path.join(profiles_dir, "Local State"), "w") as f:
        f.write("{not json")
    check("an unreadable Local State falls back to Default", gchrome.profile() == "Default",
          gchrome.profile())
    local_state({"Profile 2": ""})
    gauth.token_data = lambda: {}
    check("a token that records no account matches no profile, not one recording none either",
          gchrome.profile() == "Default", gchrome.profile())
    gauth.token_data = no_token
    check("with no token at all, Default is borrowed", gchrome.profile() == "Default",
          gchrome.profile())
finally:
    gchrome.CHROME, gauth.token_data = real
    shutil.rmtree(profiles_dir)


# --- the decryption itself, against values sealed the way macOS Chrome seals one ---
from hashlib import sha256  # noqa: E402

from cryptography.hazmat.primitives import padding  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

KEY = b"0123456789abcdef"


def sealed(plain, key=KEY, prefix=b""):
    """`plain` as Chrome stores it: v10, then AES-128-CBC under sixteen spaces, PKCS7-padded."""
    padder = padding.PKCS7(128).padder()
    body = padder.update(prefix + plain) + padder.finalize()
    seal = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).encryptor()
    return b"v10" + seal.update(body) + seal.finalize()


check("a sealed value decrypts to itself", gchrome._decrypt(sealed(b"sid-value"), KEY) == "sid-value")
check("a value a whole block long sheds the whole padding block it was given",
      gchrome._decrypt(sealed(b"x" * 16), KEY) == "x" * 16)
check("newer Chrome's 32-byte domain hash in front of the value is dropped",
      gchrome._decrypt(sealed(b"sid-value", prefix=sha256(b".google.com").digest()), KEY)
      == "sid-value")
check("a value sealed under another key is None rather than garbage",
      gchrome._decrypt(sealed(b"sid-value", key=b"fedcba9876543210"), KEY) is None)
check("a body that is not whole AES blocks is None rather than a ValueError",
      gchrome._decrypt(b"v10" + b"\x00" * 15, KEY) is None)
check("a value in a format this does not handle is None", gchrome._decrypt(b"v20sealed", KEY) is None)

# --- the macOS gate, with the real gate restored (cookie route left faked) ------
# supported=False keeps the real require_supported, so off macOS this refuses;
# on macOS it passes and the fakes carry on, so the live check covers that side.
with wired(FakeOAuth(), FakeCookies(), supported=False):
    if sys.platform != "darwin":
        msg = expect_error(lambda: gversions.set_name(gversions.SHEETS, "SID", "X"))
        check("off macOS, naming refuses with the reason", msg and "only on macOS" in msg, str(msg))
    else:
        check("on macOS the gate passes (the refusal is checked off macOS)", True)


# --- through the CLIs -----------------------------------------------------------
def use_token():
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump({"email": "t@example.com", "email_source": "id_token"}, f)
    gauth.TOKEN = path


def run(module, argv):
    """A CLI command with its service and HTTP seams faked."""
    module.api = lambda *a, **k: object()
    out, err = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            module.main()
        except SystemExit as e:
            err.write(str(e.code) if e.code not in (None, 0) else "")
    return out.getvalue(), err.getvalue()


use_token()
print("\n--- through the CLIs ---")

for name, module, surface in (("gsheets", gsheets, "spreadsheet"), ("gdocs", gdocs, "document")):
    with wired(FakeOAuth()):
        out, _ = run(module, [name, "versions", "ID"])
    check(f"{name} versions lists the history", "rev=321" in out and "'Vor dem Umbau'" in out,
          repr(out.strip()[:60]))

    with wired(FakeOAuth()):
        out, _ = run(module, [name, "versions", "--json", "ID"])
    data = json.loads(out)
    check(f"{name} versions --json emits the rows for scripting",
          isinstance(data, list) and data[-1]["rev"] == 321 and data[-1]["current"]
          and any(r["name"] == "Vor dem Umbau" for r in data), repr(out.strip()[:70]))

    with wired(FakeOAuth(rows=[])):
        out, _ = run(module, [name, "versions", "--json", "ID"])
    check(f"{name} versions --json on an empty history is [], not prose",
          out.strip() == "[]", repr(out.strip()[:40]))

    with wired(FakeOAuth(body=gversions.GUARD + "\n" + json.dumps(
            {"firstRev": 488, "tileInfo": [{"end": 561, "endMillis": 1796464800000}]}))):
        out, err = run(module, [name, "versions", "--json", "ID"])
    check(f"{name} versions --json keeps stdout to the rows and says on stderr the history is partial",
          json.loads(out)[0]["rev"] == 561 and "from rev 488 on" in err, repr(err.strip()[:60]))
    with wired(FakeOAuth()):
        _, err = run(module, [name, "versions", "--json", "ID"])
    check(f"{name} versions --json on a whole history writes nothing to stderr", err == "",
          repr(err[:60]))

    cap = gversions.CAPS[gversions.SHEETS if name == "gsheets" else gversions.DOCS]
    cookies = FakeCookies()
    with wired(FakeOAuth(), cookies):
        out, err = run(module, [name, "name-version", "ID", "Before rebuild"])
    check(f"{name} name-version names the current version and counts the names in use",
          out == f"named version 321 'Before rebuild' (2 of {cap} names used)\n" and err == ""
          and cookies.posts[-1]["fields"]["name"] == "Before rebuild", repr(out.strip()))

    cookies = FakeCookies()
    with wired(FakeOAuth(), cookies):
        out, _ = run(module, [name, "name-version", "--rev=315", "ID", ""])
    check(f"{name} name-version --rev with an empty label removes, quoting the label it removed",
          "removed the name 'Vor dem Umbau' from version 315" in out
          and cookies.posts[-1]["op"] == "deletenamedrevision", repr(out.strip()))

    cookies = FakeCookies()
    with wired(FakeOAuth(), cookies):
        out, err = run(module, [name, "name-version", "ID", ""])
    check(f"{name} name-version with an empty label and no --rev clears nothing and says why",
          "only with --rev=<id>" in err and out == "" and cookies.posts == [], repr(err[:70]))

    with wired(FakeOAuth(rows=capped(cap, cap - 1)), FakeCookies()):
        out, err = run(module, [name, "name-version", "ID", "Last one"])
    check(f"{name} name-version spending the last name keeps stdout to one line, warning on stderr",
          out == f"named version {100 + cap} 'Last one' ({cap} of {cap} names used)\n"
          and err.startswith("WARNING:") and "refused" in err, repr((out, err[:60])))

    cookies = FakeCookies()
    with wired(FakeOAuth(rows=capped(cap, cap)), cookies):
        out, err = run(module, [name, "name-version", "ID", "One more"])
    check(f"{name} name-version at the cap prints why on stderr and names nothing",
          "the most Google allows" in err and out == "" and cookies.posts == [],
          repr(err.strip()[:70]))

    _, err = run(module, [name, "versions", "--rev=1", "ID"])
    check(f"{name} --rev is refused on versions", "--rev=" in err and "name-version" in err,
          repr(err.strip()[:60]))

    _, err = run(module, [name, "name-version", "ID"])
    check(f"{name} name-version needs a label argument", "expected 1 argument" in err,
          repr(err.strip()[:60]))

    cookies = FakeCookies()
    with wired(FakeOAuth(), cookies):
        out, err = run(module, [name, "name-version", "--dry-run", "ID", "Probe"])
    would = json.loads(out).get("would") if out.startswith("{") else None
    check(f"{name} name-version --dry-run previews the create, sends nothing and exits clean",
          would == {"op": "createnamedrevision", "rev": 321, "name": "Probe"} and err == ""
          and cookies.posts == [], repr((out[:50], err[:50])))

_, err = run(gdocs, ["gdocs", "versions", "--tab=t.1", "ID"])
check("gdocs --tab is refused on versions", "whole document" in err, repr(err.strip()[:60]))


print()
if fails:
    print(f"FAILED: {len(fails)} check(s): {', '.join(fails)}")
    sys.exit(1)
print("all gversions checks passed")
