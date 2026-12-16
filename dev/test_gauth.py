#!/usr/bin/env python3
"""Cover the shared credential core, which both CLIs now depend on.

The refresh path is the one that has broken before: Credentials.to_json() drops
keys it does not know, so the account recorded in token.json vanished on the
first refresh. Nothing here touches the network or the real token.
"""

import json
import os
import shlex
import socket
import stat
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))
import contextlib  # noqa: E402
import io  # noqa: E402

from googleapiclient.errors import HttpError  # noqa: E402

import gauth  # noqa: E402
from google.auth.exceptions import RefreshError  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + detail) if detail else ''}")
    if not cond:
        fails.append(name)


class FakeCreds:
    """Stands in for google.oauth2.credentials.Credentials."""

    refreshed = False

    def __init__(self, data, valid):
        self.data = data
        self.valid = valid

    @staticmethod
    def from_authorized_user_info(data):
        return FakeCreds(data, FakeCreds.start_valid)

    refuse = False

    def refresh(self, request):
        if FakeCreds.refuse:
            raise RefreshError("invalid_grant: Token has been expired or revoked.",
                               {"error": "invalid_grant"})
        FakeCreds.refreshed = True
        self.valid = True

    def to_json(self):
        # Deliberately lossy, exactly like the real one: no email, no email_source.
        return json.dumps({"token": "fresh", "refresh_token": "r",
                           "scopes": [gauth.SHEETS_SCOPE, gauth.DOCS_SCOPE]})


def use_token(**extra):
    fd, path = tempfile.mkstemp(suffix=".json")
    data = {"token": "old", "refresh_token": "r", "email": "tester@example.com",
            "email_source": "id_token", "scopes": [gauth.SHEETS_SCOPE]}
    data.update(extra)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    gauth.TOKEN = path
    return path


print("=== gauth.py credential core (no network) ===")
gauth.Credentials = FakeCreds
gauth.Request = lambda: "request"

# an expired token must refresh AND keep the keys to_json() throws away
path = use_token()
FakeCreds.start_valid, FakeCreds.refreshed = False, False
gauth.credentials()
saved = json.load(open(path))
check("an invalid token is refreshed", FakeCreds.refreshed)
check("the refreshed token is written", saved["token"] == "fresh", saved["token"])
check("email survives the refresh", saved.get("email") == "tester@example.com",
      repr(saved.get("email")))
check("email_source survives the refresh", saved.get("email_source") == "id_token",
      repr(saved.get("email_source")))
check("the token file stays private",
      stat.S_IMODE(os.stat(path).st_mode) == 0o600, oct(stat.S_IMODE(os.stat(path).st_mode)))
os.unlink(path)

# a still-valid token must not be rewritten at all
path = use_token(token="untouched")
FakeCreds.start_valid, FakeCreds.refreshed = True, False
gauth.credentials()
check("a valid token is left alone",
      not FakeCreds.refreshed and json.load(open(path))["token"] == "untouched")
os.unlink(path)

# a failed write must not leave the directory littered with temp files
path = use_token()
before = set(os.listdir(os.path.dirname(path)))
try:
    gauth.write_token({"bad": {1, 2}})  # a set is not JSON-serialisable
    check("an unserialisable write raises", False, "no exception")
except TypeError:
    check("an unserialisable write raises", True)
leaked = [f for f in set(os.listdir(os.path.dirname(path))) - before
          if f.startswith(".token.")]
check("a failed write leaves no temp file", not leaked, str(leaked))
check("a failed write leaves the old token intact",
      json.load(open(path))["token"] == "old")
os.unlink(path)

# the scope preflight, and the account label's provenance
path = use_token()
try:
    gauth.require_scope(gauth.DOCS_SCOPE, "Google Docs")
    msg = None
except gauth.ToolError as e:
    msg = str(e)
check("a missing scope is refused with the fix", msg and "auth.py" in msg, str(msg)[:50])
gauth.require_scope(gauth.SHEETS_SCOPE, "Sheets")
check("a present scope passes silently", True)
check("an attested account prints bare", gauth.account() == "tester@example.com")
os.unlink(path)

path = use_token(email_source="inferred")
check("an inferred account is labelled", "inferred" in gauth.account(), gauth.account())
os.unlink(path)

# split_flags: a dropped flag is how a mistyped --dry-run writes for real
def flags_of(argv, valued=("tab",), known=("--dry-run",)):
    try:
        return gauth.split_flags(argv, valued, known), None
    except gauth.ToolError as e:
        return None, str(e)


(values, flags, rest), err = flags_of(["t", "cmd", "--dry-run", "ID"])
check("a known bare flag is kept", flags == {"--dry-run"} and rest == ["t", "cmd", "ID"])
check("an absent valued flag reads as None", values["tab"] is None, repr(values["tab"]))

(values, _, _), err = flags_of(["t", "cmd", "--tab=t.1", "ID"])
check("a valued flag keeps its value", values["tab"] == "t.1")

(values, _, _), err = flags_of(["t", "cmd", "--tab=", "ID"])
check("an empty value stays distinct from absent", values["tab"] == "", repr(values["tab"]))

_, err = flags_of(["t", "cmd", "--dryrun", "ID"])
check("a mistyped flag is refused, not dropped",
      err and "unknown option: --dryrun" in err, str(err)[:50])
check("the refusal lists what is accepted", err and "--dry-run" in err and "--tab=" in err)

_, err = flags_of(["t", "cmd", "--nope=1", "ID"])
check("an unknown valued flag is refused too",
      err and "--nope=1" in err, str(err)[:40])

(values, flags, rest), err = flags_of(["t", "cmd", "--", "--dryrun", "--tab=x"])
check("everything after -- is positional",
      err is None and rest == ["t", "cmd", "--dryrun", "--tab=x"] and not flags, str(rest))

# GAPI_RETRIES: a convenience knob must never take the tool down
def with_env(value):
    """Run retry_count() with GAPI_RETRIES set (or unset for None)."""
    import io, contextlib
    old = os.environ.get("GAPI_RETRIES")
    if value is None:
        os.environ.pop("GAPI_RETRIES", None)
    else:
        os.environ["GAPI_RETRIES"] = value
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return gauth.retry_count(), err.getvalue()
    finally:
        if old is None:
            os.environ.pop("GAPI_RETRIES", None)
        else:
            os.environ["GAPI_RETRIES"] = old


# The retired GTOOLS_ spelling still has to reach the code, or a caller that set
# it loses the setting with nothing said – a build that set the old name would
# have stopped counting its calls.
def with_both(new, old):
    """retry_count() with GAPI_RETRIES=new and GTOOLS_RETRIES=old, either None."""
    keep = {k: os.environ.get(k) for k in ("GAPI_RETRIES", "GTOOLS_RETRIES")}
    for name, value in (("GAPI_RETRIES", new), ("GTOOLS_RETRIES", old)):
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value
    try:
        return gauth.retry_count()
    finally:
        for name, value in keep.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


check("the retired GTOOLS_ name is still honoured", with_both(None, "7") == 7)
check("the new name wins where both are set", with_both("5", "7") == 5)

# A message that named the new variable would send someone editing a line they
# never wrote, so it has to name the one actually set.
_, complaint = with_env("nope")
check("a bad value names the variable that carries it", "GAPI_RETRIES=" in complaint, complaint)
os.environ["GTOOLS_RETRIES"] = "nope"
os.environ.pop("GAPI_RETRIES", None)
import io, contextlib
_err = io.StringIO()
with contextlib.redirect_stderr(_err):
    gauth.retry_count()
os.environ.pop("GTOOLS_RETRIES", None)
check("under the old name, that name", "GTOOLS_RETRIES=" in _err.getvalue(), _err.getvalue())

n, err = with_env(None)
check("unset means the default", n == gauth.RETRY_DEFAULT == 3 and not err, f"{n} {err!r}")

n, err = with_env("7")
check("a valid override is honoured", n == 7 and not err, f"{n} {err!r}")

n, err = with_env("0")
check("zero disables retries", n == 0 and not err, f"{n} {err!r}")

n, err = with_env("nope")
check("a non-numeric value falls back, loudly",
      n == gauth.RETRY_DEFAULT and "not a number" in err, f"{n} {err.strip()!r}")

# range(num_retries + 1) would be empty, so a negative would skip the request
n, err = with_env("-1")
check("a negative value clamps to 0, not to never-run",
      n == 0 and "negative" in err, f"{n} {err.strip()!r}")

n, err = with_env("500")
check("an absurd value is capped",
      n == gauth.RETRY_CEILING and "cap" in err, f"{n} {err.strip()!r}")

check("the ceiling keeps the worst case sane", gauth.RETRY_CEILING <= 10)

# a missing token must say what to run, not raise
gauth.TOKEN = "/nonexistent/token.json"
try:
    gauth.token_data()
    msg = None
except gauth.ToolError as e:
    msg = str(e)
check("a missing token names auth.py", msg and "auth.py" in msg, str(msg)[:40])

# --- the per-minute quota: a second policy, not a bigger number ------------
# Body shaped like the 19 real ones: 429, RATE_LIMIT_EXCEEDED, names the limit.
QUOTA_BODY = (b'{"error": {"code": 429, "message": "Quota exceeded for quota metric '
              b"'Read requests' and limit 'Read requests per minute per user' of service "
              b'\'sheets.googleapis.com\' for consumer \'project_number:1\'."}}')
BLIP_BODY = b'{"error": {"code": 429, "message": "Too many requests"}}'


class Resp:
    def __init__(self, status):
        self.status = status
        self.reason = "x"


print("\n--- per-minute quota ---")
check("a quota 429 is recognised", gauth.minute_limit(HttpError(Resp(429), QUOTA_BODY)))
check("a bare 429 is not – it wants the short backoff",
      not gauth.minute_limit(HttpError(Resp(429), BLIP_BODY)))
check("a 5xx is not", not gauth.minute_limit(HttpError(Resp(503), QUOTA_BODY)))
check("a 403 naming a quota is not either",
      not gauth.minute_limit(HttpError(Resp(403), QUOTA_BODY)))
check("the limit is named for the message",
      gauth.quota_limit_name(HttpError(Resp(429), QUOTA_BODY))
      == "Read requests per minute per user",
      gauth.quota_limit_name(HttpError(Resp(429), QUOTA_BODY)))


def with_quota_env(value):
    old = os.environ.get("GAPI_QUOTA_WAIT")
    if value is None:
        os.environ.pop("GAPI_QUOTA_WAIT", None)
    else:
        os.environ["GAPI_QUOTA_WAIT"] = value
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return gauth.quota_waits(), err.getvalue()
    finally:
        if old is None:
            os.environ.pop("GAPI_QUOTA_WAIT", None)
        else:
            os.environ["GAPI_QUOTA_WAIT"] = old


waits, err = with_quota_env(None)
check("the default sums past a 60s window", waits == (20, 40) and sum(waits) >= 60, str(waits))
check("a custom list is honoured", with_quota_env("5,10,15")[0] == (5, 10, 15))
check("0 turns the waiting off", with_quota_env("0")[0] == ())
check("empty turns it off too", with_quota_env("")[0] == ())
waits, err = with_quota_env("nope")
check("garbage falls back, loudly", waits == (20, 40) and "comma-separated" in err, err.strip()[:40])
waits, err = with_quota_env("20,-5")
check("a negative wait falls back", waits == (20, 40) and "negative" in err, err.strip()[:40])


def run_request(waits, failures):
    """Drive RetryingRequest.execute with a scripted sequence of failures."""
    import googleapiclient.http as ghttp
    attempts, slept = [], []

    def fake(self, http=None, num_retries=0):
        attempts.append(num_retries)
        if len(attempts) <= failures[0]:
            raise HttpError(Resp(429), failures[1])
        return "ok"

    real_exec, real_sleep, real_waits = ghttp.HttpRequest.execute, gauth.time.sleep, gauth.QUOTA_WAITS
    ghttp.HttpRequest.execute = fake
    gauth.time.sleep = lambda s: slept.append(s)
    gauth.QUOTA_WAITS = waits
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            result = object.__new__(gauth.RetryingRequest).execute()
    except HttpError:
        result = "raised"
    finally:
        ghttp.HttpRequest.execute, gauth.time.sleep = real_exec, real_sleep
        gauth.QUOTA_WAITS = real_waits
    return result, attempts, slept, err.getvalue()


result, attempts, slept, err = run_request((20, 40), (2, QUOTA_BODY))
check("a quota 429 is waited out and retried", result == "ok" and len(attempts) == 3, str(attempts))
check("the waits are the fixed ones, in order", slept == [20, 40], str(slept))
check("each wait is announced, not silent", err.count("waiting") == 2, repr(err[:60]))
check("the announcement names the limit", "Read requests per minute" in err)
check("the short backoff is still asked for", attempts == [gauth.RETRIES] * 3, str(attempts))

result, attempts, slept, err = run_request((20, 40), (9, QUOTA_BODY))
check("it gives up after the last wait", result == "raised" and slept == [20, 40], str(slept))

result, attempts, slept, err = run_request((20, 40), (1, BLIP_BODY))
check("a bare 429 is not waited out", result == "raised" and slept == [], str(slept))

result, attempts, slept, err = run_request((), (1, QUOTA_BODY))
check("turning it off raises at once", result == "raised" and slept == [] and not err, str(slept))

# --- counting calls, the unit the quota is actually spent in ---------------
check("a read is told from a write by method",
      gauth.call_kind("https://sheets.googleapis.com/v4/spreadsheets/X", "GET")
      == ("sheets", "read")
      and gauth.call_kind("https://sheets.googleapis.com/v4/spreadsheets/X", "PUT")
      == ("sheets", "write"))
check("each API is counted apart, as Google meters them",
      gauth.call_kind("https://docs.googleapis.com/v1/documents/X", "POST") == ("docs", "write"))
check("an unparseable uri still counts as something",
      gauth.call_kind("", "POST") == ("api", "write"))
# Drive has no host of its own, so its host's first label would count it as "www"
check("Drive, served from www.googleapis.com, is counted by its path",
      gauth.call_kind("https://www.googleapis.com/drive/v3/files/X/comments", "GET")
      == ("drive", "read")
      and gauth.call_kind("https://www.googleapis.com/drive/v3/files/X/comments/C/replies",
                          "POST") == ("drive", "write"))

def call(at, kind="read", size=0, pid=1):
    return gauth.Call(1000.0 + at, "sheets", kind, size, pid)


counter = gauth.Calls()
counter.log = [call(t) for t in (0, 1, 2, 3, 4, 200, 201)] + [call(0, "write")]
check("totals are kept per quota",
      counter.counts() == {("sheets", "read"): 7, ("sheets", "write"): 1},
      str(counter.counts()))
# The total is the number that misleads: 7 reads is fine, 7 reads in 4s may not be
check("the peak is the busiest window, not the run",
      counter.peak("sheets", "read") == 5, str(counter.peak("sheets", "read")))
check("the report names both", "sheets read 7 (peak 5/60s)" in counter.report(),
      counter.report())
check("nothing called reports nothing", gauth.Calls().report() is None)

steady = gauth.Calls()
steady.log = [call(i) for i in range(70)]
# A closed window would say 61 here and cry wolf against a limit of exactly 60
check("a call exactly a window old has aged out", steady.peak("sheets", "read") == 60,
      str(steady.peak("sheets", "read")))

# payload bytes, the figure that decides whether a bundle needs splitting
sized = gauth.Calls()
sized.log = [call(0, "write", 400 * 1024), call(1, "write", 12 * 1024)]
check("the report carries the payload and the largest single one",
      "412 KB sent, largest 400 KB" in sized.report(), sized.report())
check("a read-only run says nothing about bytes", "sent" not in counter.report(),
      counter.report())
check("sizes are named at the scale the cap is",
      (gauth.human_size(900), gauth.human_size(414 * 1024), gauth.human_size(2 << 20))
      == ("900 B", "414 KB", "2.0 MB"))

# --- collecting across processes, which is the only way a peak means anything

def with_stats_env(value):
    old = os.environ.get("GAPI_STATS")
    if value is None:
        os.environ.pop("GAPI_STATS", None)
    else:
        os.environ["GAPI_STATS"] = value
    try:
        return gauth.stats_target()
    finally:
        if old is None:
            os.environ.pop("GAPI_STATS", None)
        else:
            os.environ["GAPI_STATS"] = old


check("stats are off unless asked for",
      with_stats_env(None) == (False, None) and with_stats_env("") == (False, None))
check("1 turns them on, in this process", with_stats_env("1") == (True, None))
check("0 and off keep them off",
      with_stats_env("0") == (False, None) and with_stats_env("off") == (False, None))
check("a path turns on collecting", with_stats_env("/tmp/x.jsonl") == (True, "/tmp/x.jsonl"))
check("~ is expanded, so a path from a shell survives",
      with_stats_env("~/x.jsonl")[1] == os.path.expanduser("~/x.jsonl"))

shared = tempfile.mkstemp(suffix=".jsonl")[1]
os.unlink(shared)
# Two "processes", each seeing only its own half of one 60-second window
first, second = gauth.Calls(shared), gauth.Calls(shared)
for i in range(4):
    first.log.append(call(i, pid=11))
    first._append(first.log[-1])
for i in range(3):
    second.log.append(call(i, pid=22))
    second._append(second.log[-1])
check("every process's calls survive concurrent appends",
      len(second.records()) == 7, str(len(second.records())))
# 3 alone would pass a budget the pipeline is actually blowing
check("the peak spans the whole run, not one process",
      second.peak("sheets", "read") == 7, str(second.peak("sheets", "read")))
check("the report says how many processes it covers",
      "7 API call(s) in 2 processes" in second.report(), second.report())

with open(shared, "a") as f:
    f.write("{ torn\n")
check("a torn line is skipped, not fatal", len(second.records()) == 7,
      str(len(second.records())))

blocked = gauth.Calls(os.path.join(shared, "nope", "x.jsonl"))
err = io.StringIO()
with contextlib.redirect_stderr(err):
    blocked.record("sheets", "read")
    blocked.record("sheets", "read")
check("an unusable path degrades to this process, loudly",
      len(blocked.records()) == 2 and "cannot collect" in err.getvalue(),
      err.getvalue().strip()[:50])
check("it complains once, not per call", err.getvalue().count("cannot collect") == 1)
os.unlink(shared)

# every attempt spends quota, so the quota waits must each be counted
before = len(gauth.calls.log)
run_request((20, 40), (2, QUOTA_BODY))
check("a waited-out retry counts as another call",
      len(gauth.calls.log) - before == 3, str(len(gauth.calls.log) - before))

# --- the address race: an IPv6 that swallows packets must not hang a call ---
print("\n--- IPv6 / IPv4 race ---")
V6, V4 = socket.AF_INET6, socket.AF_INET
# The resolver's order on the connection that hung: IPv6 addresses come first
INFOS = [(V6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 443, 0, 0)),
         (V6, socket.SOCK_STREAM, 6, "", ("2001:db8::2", 443, 0, 0)),
         (V4, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))]
REAL_HANDSHAKE = gauth.handshake


def race_with(behaviour, head_start=0.05, give_up=1.0, infos=INFOS):
    """A race against scripted handshakes, per family: seconds until it answers,
    "refused", or "silent" – no answer before its timeout.

    The fake stays installed afterwards: a loser still running must not reach
    the real handshake, which would dial these addresses for real.
    """
    tried = []

    def handshake(family, address, timeout):
        tried.append(address[0])
        how = behaviour[family]
        if how == "refused":
            raise ConnectionRefusedError(address[0])
        if how == "silent":
            time.sleep(timeout)
            raise socket.timeout("timed out")
        time.sleep(how)

    gauth.handshake = handshake
    start = time.monotonic()
    won = gauth.race(infos, head_start, give_up)
    return won, time.monotonic() - start, tried


won, took, tried = race_with({V6: 0, V4: 0})
check("an IPv6 that answers wins, and IPv4 is never dialled",
      won == V6 and tried == ["2001:db8::1"], f"{won} {tried}")
won, took, tried = race_with({V6: 0, V4: 0}, infos=INFOS[::-1])
check("a resolver listing IPv4 first is followed, IPv6 never dialled",
      won == V4 and tried == ["192.0.2.1"], f"{won} {tried}")
won, took, tried = race_with({V6: "silent", V4: 0})
check("an IPv6 that swallows packets loses to IPv4 after the head start",
      won == V4 and 0.05 <= took < 0.5, f"{won} {took:.2f}s")
check("one address per family is dialled, the resolver's first of each",
      tried == ["2001:db8::1", "192.0.2.1"], str(tried))
won, took, _ = race_with({V6: "refused", V4: 0}, head_start=5)
check("a refused IPv6 starts IPv4 at once, not after the head start",
      won == V4 and took < 1, f"{won} {took:.2f}s")
won, took, _ = race_with({V6: 0.2, V4: 0.6})
check("a slow IPv6 races on once IPv4 has joined", won == V6, f"{won} {took:.2f}s")
won, took, _ = race_with({V6: "silent", V4: "silent"}, give_up=0.3)
check("silence on both is None, at the deadline",
      won is None and 0.3 <= took < 1, f"{won} {took:.2f}s")
won, took, _ = race_with({V6: "refused", V4: "refused"}, give_up=5)
check("refusal on both is None at once, the deadline not waited out",
      won is None and took < 1, f"{won} {took:.2f}s")
won, _, _ = race_with({V4: 0}, infos=INFOS[2:])
check("a single family races alone", won == V4, str(won))

listener = socket.socket(V4, socket.SOCK_STREAM)
listener.bind(("127.0.0.1", 0))
listener.listen(1)
port = listener.getsockname()[1]
try:
    REAL_HANDSHAKE(V4, ("127.0.0.1", port), 1)
    answered = True
except OSError:
    answered = False
listener.close()
try:
    REAL_HANDSHAKE(V4, ("127.0.0.1", port), 1)
    refused = False
except OSError:
    refused = True
check("the real handshake completes against a listener on loopback", answered)
check("and fails once nothing listens there", refused)

ORIGINAL = gauth.getaddrinfo.__wrapped__
check("the resolver is replaced on import", socket.getaddrinfo is gauth.getaddrinfo)
raced, verdict = [], [V4]


def fake_race(infos):
    raced.append(infos)
    if isinstance(verdict[0], Exception):
        raise verdict[0]
    return verdict[0]


gauth.plain_getaddrinfo = lambda host, port, *rest: list(INFOS)
gauth.race = fake_race
gauth.fallbacks.clear()
got = socket.getaddrinfo("sheets.googleapis.com", 443, 0, socket.SOCK_STREAM)
check("a Google host's addresses come back in the order they answered",
      [info[0] for info in got] == [V4, V6, V6], str([info[0] for info in got]))
check("with none of them dropped", sorted(got) == sorted(INFOS))
socket.getaddrinfo("sheets.googleapis.com", 443)
check("a fallback is remembered, not raced per connection", len(raced) == 1, str(len(raced)))
gauth.fallbacks[("sheets.googleapis.com", 443)] = (V4, time.monotonic() - gauth.REMEMBER - 1)
socket.getaddrinfo("sheets.googleapis.com", 443)
check("an old fallback is raced again", len(raced) == 2, str(len(raced)))
# A remembered IPv6 win is what would hang after a move from Wi-Fi to a hotspot
raced.clear()
gauth.fallbacks.clear()
verdict[0] = V6
socket.getaddrinfo("sheets.googleapis.com", 443)
socket.getaddrinfo("sheets.googleapis.com", 443)
check("a win by the resolver's first family is raced again at the next connection",
      len(raced) == 2 and not gauth.fallbacks, f"{len(raced)} races, kept {gauth.fallbacks}")
raced.clear()
verdict[0] = V4
gauth.plain_getaddrinfo = lambda host, port, *rest: INFOS[::-1]
socket.getaddrinfo("sheets.googleapis.com", 443)
socket.getaddrinfo("sheets.googleapis.com", 443)
check("first meaning the resolver's first – IPv4 where it lists IPv4 first",
      len(raced) == 2 and not gauth.fallbacks, f"{len(raced)} races, kept {gauth.fallbacks}")
gauth.plain_getaddrinfo = lambda host, port, *rest: list(INFOS)
gauth.fallbacks[("sheets.googleapis.com", 443)] = (V4, time.monotonic() - gauth.REMEMBER - 1)
verdict[0] = V6
socket.getaddrinfo("sheets.googleapis.com", 443)
check("and an old fallback is dropped once the first family wins again",
      not gauth.fallbacks, str(gauth.fallbacks))
raced.clear()
check("another host is left alone, unraced",
      socket.getaddrinfo("example.com", 443) == INFOS and not raced)
check("a caller asking for one family is not second-guessed",
      socket.getaddrinfo("docs.googleapis.com", 443, V6) == INFOS and not raced)
check("nor one asking for anything but TCP, which a handshake says nothing about",
      socket.getaddrinfo("docs.googleapis.com", 443, 0, socket.SOCK_DGRAM) == INFOS
      and not raced)

verdict[0] = None
try:
    socket.getaddrinfo("www.googleapis.com", 443)
    dead = "returned"
except gauth.Unreachable as err:
    dead = str(err)
check("no handshake at all is Unreachable, naming the host and the families",
      "no connection to www.googleapis.com over IPv6 or IPv4 within" in dead
      and "network" in dead, dead)
check("and is not remembered, so the next call races again",
      ("www.googleapis.com", 443) not in gauth.fallbacks)


def stack_races():
    """How often the real httplib2 + client-library stack raced before giving up."""
    import httplib2
    from googleapiclient.http import HttpRequest
    raced.clear()
    gauth.fallbacks.clear()
    # proxy_info=None, so a proxy in the environment cannot route this to a real host
    request = HttpRequest(httplib2.Http(proxy_info=None), lambda resp, content: content,
                          "https://sheets.googleapis.com/v4/spreadsheets/x")
    request._sleep = lambda seconds: None
    try:
        request.execute(num_retries=3)
        return "returned", len(raced), None
    except Exception as err:
        return type(err).__name__, len(raced), err


verdict[0] = None
outcome, races, _ = stack_races()
check("a dead network is retried neither by httplib2 nor by the client library",
      (outcome, races) == ("Unreachable", 1), f"{outcome}, {races} race(s)")
verdict[0] = ConnectionRefusedError(gauth.errno.ECONNREFUSED, "refused")
outcome, races, _ = stack_races()
# the contrast that makes the errno matter: this one IS retried
check("whereas a refused connection is retried as before",
      (outcome, races) == ("ConnectionRefusedError", 4), f"{outcome}, {races} race(s)")

from google.auth.exceptions import TransportError  # noqa: E402


def refresh_failing(inner):
    """A refresh whose transport fails the way requests wraps it."""
    def refresh(self, request):
        try:
            try:
                raise inner
            except OSError as err:
                raise ConnectionError("Max retries exceeded") from err
        except ConnectionError as err:
            raise TransportError(err) from err
    real, FakeCreds.refresh = FakeCreds.refresh, refresh
    path = use_token()
    FakeCreds.start_valid = False
    try:
        gauth.credentials()
        return "returned"
    except Exception as err:
        return type(err).__name__
    finally:
        FakeCreds.refresh = real
        os.unlink(path)


check("a refresh on a dead network raises Unreachable, not requests' wrapping of it",
      refresh_failing(gauth.Unreachable(gauth.errno.EHOSTUNREACH, "x")) == "Unreachable")
check("any other transport failure is left as it was",
      refresh_failing(ConnectionResetError("reset")) == "TransportError")


def refresh_mid_run():
    """A token expiring mid-run, refreshed by the HTTP layer through httplib2."""
    import datetime
    import google_auth_httplib2
    import httplib2
    from google.oauth2.credentials import Credentials
    raced.clear()
    gauth.fallbacks.clear()
    creds = Credentials(token="t", refresh_token="r", client_id="c", client_secret="s",
                        token_uri="https://oauth2.googleapis.com/token",
                        expiry=datetime.datetime(2000, 1, 1))
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(proxy_info=None))
    try:
        http.request("https://sheets.googleapis.com/v4/spreadsheets/x")
        return "returned", len(raced), None
    except Exception as err:
        return type(err).__name__, len(raced), err


verdict[0] = None
outcome, races, _ = refresh_mid_run()
check("a refresh mid-run raises it unwrapped too, after one race",
      (outcome, races) == ("Unreachable", 1), f"{outcome}, {races} race(s)")

# --- offline: the name does not resolve at all ------------------------------
lookups = []


def offline(host, port, *rest):
    """What a Mac with no network answers, at once."""
    lookups.append(host)
    raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")


gauth.plain_getaddrinfo = offline
try:
    socket.getaddrinfo("sheets.googleapis.com", 443)
    failed = None
except socket.gaierror as err:
    failed = err
check("offline, a Google host fails as Unresolvable – still a gaierror to every library",
      isinstance(failed, gauth.Unresolvable), type(failed).__name__)
check("saying which host, and what to check",
      str(failed) == "cannot resolve sheets.googleapis.com – is the network down?", str(failed))
try:
    socket.getaddrinfo("example.com", 443)
    other = None
except socket.gaierror as err:
    other = err
check("any other host's failure is left exactly as it was", type(other) is socket.gaierror,
      type(other).__name__)
lookups.clear()
outcome, _, err = stack_races()
check("the Sheets call still retries it, as it retried every failed lookup",
      outcome == "ServerNotFoundError" and len(lookups) == 4, f"{outcome}, {len(lookups)} lookups")
check("and the reason is found under httplib2's wrapping",
      isinstance(gauth.network_failure(err), gauth.Unresolvable))
outcome, _, err = refresh_mid_run()
check("and under a mid-run refresh's TransportError around httplib2's",
      outcome == "TransportError" and isinstance(gauth.network_failure(err), gauth.Unresolvable),
      outcome)
check("a refresh offline raises Unresolvable, unwrapped",
      refresh_failing(gauth.Unresolvable(socket.EAI_NONAME, "x")) == "Unresolvable")
try:
    try:
        raise ConnectionResetError("reset")
    except OSError as err:
        raise TransportError(err) from err
except TransportError as err:
    wrapped = err
check("an error with no network reason under it is not taken for one",
      gauth.network_failure(wrapped) is None and gauth.network_failure(ValueError()) is None)
looping, back = ValueError("a"), KeyError("b")
looping.__cause__, back.__cause__ = back, looping
check("a chain that loops is walked once, not forever", gauth.network_failure(looping) is None)

# The two chains requests raised when a local server stalled, then cut a body short (measured).
import http.client  # noqa: E402
import requests  # noqa: E402
import urllib3  # noqa: E402

stalled = requests.exceptions.ReadTimeout("read timed out")
stalled.__context__ = urllib3.exceptions.ReadTimeoutError(None, "/", "read timed out")
stalled.__context__.__context__ = socket.timeout("timed out")
found = gauth.network_failure(stalled)
check("a reply that stalls ends in one line, saying Google did not answer in time",
      isinstance(found, gauth.Unreachable) and "did not answer in time" in str(found), str(found))
cut = requests.exceptions.ChunkedEncodingError("connection broken")
cut.__context__ = urllib3.exceptions.ProtocolError("connection broken")
cut.__context__.__context__ = http.client.IncompleteRead(b"partial", 993)
found = gauth.network_failure(cut)
check("a reply cut short ends in one line, saying the connection dropped",
      isinstance(found, gauth.Unreachable) and "dropped partway" in str(found), str(found))
gauth.plain_getaddrinfo = lambda host, port, *rest: list(INFOS)

import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location("gauth_again", os.path.join(HERE, os.pardir,
                                                                          "gauth.py"))
again = importlib.util.module_from_spec(spec)
spec.loader.exec_module(again)
check("a second copy of gauth wraps the real resolver, not the first copy's wrapper",
      again.plain_getaddrinfo is ORIGINAL)
socket.getaddrinfo = gauth.getaddrinfo

# --- an old Python's import warnings: hidden, and only those ----------------
print("\n--- import warnings on an old Python ---")
import ast  # noqa: E402
import warnings  # noqa: E402

from urllib3.exceptions import NotOpenSSLWarning  # noqa: E402

# Verbatim from Apple's 3.9.6, 2026-09-24
API_CORE_EOL = ("You are using a non-supported Python version (3.9.6). Google will not post any "
                "further updates to google.api_core supporting this Python version. Please "
                "upgrade to the latest Python version, or at least Python 3.10, and then update "
                "google.api_core.")
AUTH_EOL = ("You are using a Python version 3.9 past its end of life. Google will update "
            "google-auth with critical bug fixes on a best-effort basis, but not with any other "
            "fixes or features. Please upgrade your Python version, and then update google-auth.")
LIBRESSL = ("urllib3 v2 only supports OpenSSL 1.1.1+, currently the 'ssl' module is compiled "
            "with 'LibreSSL 2.8.3'. See: https://github.com/urllib3/urllib3/issues/3020")


def shown(message, category, module):
    """Whether a warning raised from `module` gets past the filters gauth installed."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.warn_explicit(message, category, module.replace(".", "/") + ".py", 1,
                               module=module)
    return bool(seen)


check("google-api-core's end-of-life notice is hidden",
      not shown(API_CORE_EOL, FutureWarning, "google.api_core._python_version_support"))
check("google-auth's too, from both packages that print it",
      not shown(AUTH_EOL, FutureWarning, "google.auth")
      and not shown(AUTH_EOL, FutureWarning, "google.oauth2"))
check("and urllib3's about Apple's LibreSSL", not shown(LIBRESSL, NotOpenSSLWarning, "urllib3"))
check("any other warning from Google still shows",
      shown("The parameter x is deprecated", FutureWarning, "google.auth"))
check("as do the same words from anyone else", shown(AUTH_EOL, FutureWarning, "somebody.else"))

ROOT = os.path.join(HERE, os.pardir)


def top_level(path):
    return ast.parse(open(os.path.join(ROOT, path)).read()).body


def imported(node):
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    return [node.module or ""] if isinstance(node, ast.ImportFrom) else []


late = []
for name in ("gsheets.py", "gdocs.py", "gcomments.py", "gscripts.py", "gexport.py", "auth.py"):
    order = [module for node in top_level(name) for module in imported(node)]
    google = next((i for i, module in enumerate(order) if module.startswith("google")),
                  len(order))
    ours = next((i for i, module in enumerate(order) if module in ("gauth", "gcomments")),
                len(order))
    if ours > google:
        late.append(name)
check("every module imports gauth before anything of Google's", not late, str(late))
body = top_level("gauth.py")
google = next(i for i, node in enumerate(body)
              if any(module.startswith("google") for module in imported(node)))
filters = [i for i, node in enumerate(body) if "filterwarnings" in ast.dump(node)]
check("and gauth installs its filters before its own first Google import",
      len(filters) == 2 and max(filters) < google, f"{filters} < {google}")

# --- a write that may have landed: sent once, while the rest retries as before ----
print("\n--- a write sent once ---")
import ssl  # noqa: E402

import httplib2  # noqa: E402

def bare(code):
    """A plain OSError carrying `code` – how some libraries raise, unmapped to a subclass."""
    err = OSError("raised bare")
    err.errno = code
    return err


for label, err, landed in (
        ("a timeout", socket.timeout("timed out"), True),
        ("an SSL connection cut short", ssl.SSLEOFError(8, "EOF in violation of protocol"), True),
        ("a reset connection", ConnectionResetError(), True),
        ("a broken pipe", BrokenPipeError(), True),
        ("a bare OSError carrying ECONNRESET", bare(gauth.errno.ECONNRESET), True),
        ("a refused connection", ConnectionRefusedError(), False),
        ("a bare OSError carrying ECONNREFUSED", bare(gauth.errno.ECONNREFUSED), False),
        ("a race no address won", gauth.Unreachable(gauth.errno.EHOSTUNREACH, "no route"), False),
        ("a host that did not resolve", gauth.Unresolvable(socket.EAI_NONAME, "no name"), False),
        ("an error that is no network's", ValueError("unrelated"), False)):
    check(f"after {label}, a write {'may' if landed else 'cannot'} have landed",
          gauth.may_have_landed(err) == landed)


class Answers:
    """An http object answering from a script – a status to return or an error to raise."""

    def __init__(self, *script):
        self.script, self.sent = list(script), []

    def request(self, uri, method="GET", body=None, headers=None, **kw):
        self.sent.append(method)
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        return httplib2.Response({"status": step}), b"{}"


def sent(method, *script):
    """Execute one request through RetryingRequest: (sends, outcome)."""
    http = Answers(*script)
    request = gauth.RetryingRequest(http, lambda resp, content: content, "https://x.test/v1/y",
                                    method=method, body=None if method == "GET" else "{}")
    request._sleep = lambda seconds: None
    try:
        request.execute(num_retries=3)
        return len(http.sent), "ok"
    except Exception as err:
        return len(http.sent), err


count, err = sent("POST", socket.timeout("timed out"))
check("a POST whose answer times out is sent once and ends saying it may have landed",
      count == 1 and isinstance(err, gauth.ToolError) and "may have landed" in str(err)
      and "not sent again" in str(err), f"{count}x {err}")
count, err = sent("POST", ConnectionResetError())
check("so is a POST whose connection drops after it went out",
      count == 1 and isinstance(err, gauth.ToolError), f"{count}x {err}")
for method in ("PUT", "GET"):
    count, err = sent(method, socket.timeout("timed out"))
    check(f"a {method} – safe to repeat – is still resent after a timeout",
          count == 4 and isinstance(err, socket.timeout), f"{count}x {err!r}")
count, err = sent("POST", ConnectionRefusedError())
check("a POST whose connection was refused, so never sent, is still retried",
      count == 4 and isinstance(err, ConnectionRefusedError), f"{count}x {err!r}")
count, outcome = sent("POST", 503, 200)
check("a POST answered with a 503 – an answer, not a silence – is still retried",
      (count, outcome) == (2, "ok"), f"{count}x {outcome}")

print("\n--- GAPI_ACCOUNT: a token per account ---")
home = tempfile.mkdtemp()
gauth.TOKEN = os.path.join(home, "token.json")
gauth.SECRETS = os.path.join(home, "client_secret.json")
for path, body in ((gauth.TOKEN, {"email": "a@example.com", "token": "old", "refresh_token": "r"}),
                   (os.path.join(home, "token.b@example.com.json"),
                    {"email": "b@example.com", "token": "old", "refresh_token": "r"}),
                   (gauth.SECRETS, {"installed": {"project_id": "first"}}),
                   (os.path.join(home, "client_secret.b@example.com.json"),
                    {"installed": {"project_id": "second"}})):
    with open(path, "w") as f:
        json.dump(body, f)


def picked(name, new=False):
    """token_path() with GAPI_ACCOUNT set to `name` – the file's name, or the refusal."""
    os.environ["GAPI_ACCOUNT"] = name
    try:
        return os.path.basename(gauth.token_path(new=new))
    except gauth.ToolError as err:
        return f"refused: {err}"
    finally:
        os.environ.pop("GAPI_ACCOUNT", None)


os.environ.pop("GAPI_ACCOUNT", None)
check("unset, the default token is the one", gauth.token_path() == gauth.TOKEN)
check("an account picks its own token, whatever the case it is written in",
      picked("B@Example.com") == "token.b@example.com.json", picked("B@Example.com"))
check("the default token's own account needs no second file", picked("a@example.com") ==
      "token.json", picked("a@example.com"))
said = picked("c@example.com")
check("an account with no token is refused, naming those there are and the consent to run",
      "a@example.com, b@example.com" in said and "GAPI_ACCOUNT=c@example.com" in said
      and "auth.py" in said, said[:120])
check("but names the file a first consent writes", picked("c@example.com", new=True) ==
      "token.c@example.com.json", picked("c@example.com", new=True))
for bad in ("../token", "b", "b@example.com/../x"):
    check(f"{bad!r} is refused as no address, so no path gets into a file name",
          "no email address" in picked(bad), picked(bad)[:60])

check("a consent's token goes to the account's own file, the default one's to token.json, "
      "a new account's beside it",
      [os.path.basename(gauth.token_file(e)) for e in ("B@example.com", "a@example.com",
                                                        "c@example.com")]
      == ["token.b@example.com.json", "token.json", "token.c@example.com.json"])
try:
    gauth.token_file("../x")
    said = ""
except gauth.ToolError as err:
    said = str(err)
check("and an address that is none never becomes a file name", "no address" in said, said[:60])

os.environ["GAPI_ACCOUNT"] = "b@example.com"
FakeCreds.start_valid, FakeCreds.refreshed = False, False
gauth.credentials()
own = json.load(open(os.path.join(home, "token.b@example.com.json")))
check("a refresh is written back to the account's own token, not the default one",
      own["token"] == "fresh" and own["email"] == "b@example.com"
      and json.load(open(gauth.TOKEN))["token"] == "old", own["token"])
check("an account's own client is the one in use", gauth.project() == "second", gauth.project())
check("and the others are named as what GAPI_ACCOUNT can switch to",
      gauth.other_accounts() == ["a@example.com"], str(gauth.other_accounts()))
os.environ["GAPI_ACCOUNT"] = "a@example.com"
check("an account without a client of its own uses the default one", gauth.project() == "first",
      gauth.project())


def answered(status, message):
    resp = type("R", (), {"status": status, "reason": "x"})()
    return gauth.http_error_message(HttpError(resp, json.dumps(
        {"error": {"message": message}}).encode()))


check("a file this account cannot find names the other accounts that may",
      answered(404, "File not found: X.").endswith("GAPI_ACCOUNT=b@example.com"),
      answered(404, "File not found: X."))
check("and so does a file it may not open",
      "GAPI_ACCOUNT=b@example.com" in answered(403, "The caller does not have permission"))
check("but not an API switched off, which no other account mends",
      "GAPI_ACCOUNT" not in answered(403, "Sheets API has not been used in project 1 before"))
os.environ.pop("GAPI_ACCOUNT", None)

print("\n--- a token Google will no longer refresh ---")


def refreshed_as(name):
    """credentials() for an expired token Google refuses to refresh, under GAPI_ACCOUNT=name."""
    if name:
        os.environ["GAPI_ACCOUNT"] = name
    FakeCreds.start_valid, FakeCreds.refuse = False, True
    try:
        gauth.credentials()
        return None
    except Exception as err:
        return err
    finally:
        FakeCreds.refuse = False
        os.environ.pop("GAPI_ACCOUNT", None)


err = refreshed_as("")
check("a refused refresh ends in one line with Google's reason and the consent to run, "
      "not a traceback", isinstance(err, gauth.ToolError) and "invalid_grant" in str(err)
      and "GAPI_ACCOUNT" not in str(err), str(err))
line = str(err).splitlines()[-1] if err else ""
check("as a line a shell takes whole: this interpreter on auth.py, a space in the path quoted",
      shlex.split(line) == [sys.executable, os.path.join(gauth.HERE, "auth.py")], line)
err = refreshed_as("b@example.com")
check("naming the account's own consent where GAPI_ACCOUNT picked one",
      isinstance(err, gauth.ToolError) and "GAPI_ACCOUNT=b@example.com " in str(err), str(err))
os.environ["GAPI_ACCOUNT"] = "b@example.com"
try:
    gauth.require_scope("https://example.com/missing", "Drive file", how="--files")
    said = ""
except gauth.ToolError as missing:
    said = str(missing)
os.environ.pop("GAPI_ACCOUNT", None)
words = shlex.split(said.split("Run  ")[1].split("  once")[0]) if "Run  " in said else []
check("and a missing scope names the consent of the account in use, not the default one",
      words[:1] == ["GAPI_ACCOUNT=b@example.com"] and words[-2:][0].endswith("auth.py")
      and words[-1] == "--files", said)
count, err = sent("GET", RefreshError("invalid_grant: Token has been expired or revoked."))
check("a refresh refused mid-run, inside a request, ends the same way",
      isinstance(err, gauth.ToolError) and "Consent again" in str(err) and count == 1,
      f"{count}x {err}")
count, err = sent("GET", RefreshError("Internal Failure", retryable=True))
check("but a refresh Google marks retryable – its endpoint's failure – asks for a retry, "
      "not a consent", isinstance(err, gauth.ToolError) and "try again" in str(err)
      and "Consent" not in str(err), str(err))

nested = os.path.join(tempfile.mkdtemp(), "[x] checkout")
os.makedirs(nested)
for name, address in (("token.json", "a@example.com"), ("token.b@example.com.json",
                                                        "b@example.com")):
    with open(os.path.join(nested, name), "w") as f:
        json.dump({"email": address}, f)
held, gauth.TOKEN = gauth.TOKEN, os.path.join(nested, "token.json")
check("a checkout under a directory named with [ still finds every account's token",
      gauth.known_accounts() == ["a@example.com", "b@example.com"], str(gauth.known_accounts()))
gauth.TOKEN = held

print("\nFAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
