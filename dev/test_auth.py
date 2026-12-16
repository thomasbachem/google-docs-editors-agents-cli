#!/usr/bin/env python3
"""Exercise auth.py's branches with a faked OAuth flow – no browser, no network.

Covers the cases that are otherwise only reachable by actually re-authorizing,
including a consent landing on a different Google account, which must add that
account beside the token rather than replace it.
"""

import atexit
import base64
import contextlib
import importlib
import io
import json
import os
import shutil
import sys
import tempfile

from google_auth_oauthlib.flow import WSGITimeoutError
from googleapiclient.errors import HttpError

TIMED_OUT = object()   # a consent nobody ever completed
OFFLINE = object()     # a consent whose token exchange found no network
SAID = []              # what the last run_case exited with
ASKED = []             # the scopes the last run_case's consent asked for
DRIVE = "https://www.googleapis.com/auth/drive"
SCRIPTS = "https://www.googleapis.com/auth/script.projects"

HERE = os.path.dirname(os.path.abspath(__file__))
# Every throwaway file goes in here, removed on the way out however the run ends
SCRATCH = tempfile.mkdtemp(prefix="gapi-test-")
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)
SRC = os.path.join(HERE, os.pardir, "auth.py")
GAUTH = os.path.join(HERE, os.pardir, "gauth.py")
fails = []


def jwt(email):
    def seg(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{seg({'alg': 'RS256'})}.{seg({'email': email})}.sig"


class FakeCreds:
    def __init__(self, id_token):
        self.id_token = id_token

    def to_json(self):
        return json.dumps(
            {"token": "at", "refresh_token": "rt", "scopes": ["s"], "account": ""}
        )


def http_error(status, message):
    """A real HttpError, so the check matches the way it will in production."""
    resp = type("R", (), {"status": status, "reason": "x"})()
    return HttpError(resp, json.dumps({"error": {"code": status, "message": message}}).encode(),
                     uri="https://example/probe")


class StubService:
    """Answers any probe with one prepared error – no network in the suite."""

    def __init__(self, err):
        self._err = err

    def _endpoint(self):
        outer = self

        class E:
            def get(self, **kw):
                return type("Req", (), {"execute": lambda _s: (_ for _ in ()).throw(outer._err)})()

            create = get

        return E()

    spreadsheets = documents = files = projects = _endpoint


def stub_build(disabled=(), err=None):
    def _build(name, version, credentials=None):
        if err is not None:
            return StubService(err)
        if name in disabled:
            return StubService(http_error(
                403, f"{name} API has not been used in project 42 before or it is "
                     "disabled. Enable it by visiting https://console.cloud.google.com/"
                     f"apis/api/{name}.googleapis.com/overview?project=42 then retry."))
        return StubService(http_error(404, "Requested entity was not found."))
    return _build


class FakeFlow:
    last_kwargs = {}

    def __init__(self, creds):
        self._creds = creds

    def run_local_server(self, **kw):
        FakeFlow.last_kwargs = kw
        if self._creds is TIMED_OUT:
            raise WSGITimeoutError("no response")
        if self._creds is OFFLINE:
            # fetch_token's failure as requests wraps it, around the copy's own gauth
            gauth = sys.modules["gauth"]
            try:
                raise gauth.Unresolvable(gauth.socket.EAI_NONAME,
                                         "cannot resolve oauth2.googleapis.com – "
                                         "is the network down?")
            except OSError as err:
                raise ConnectionError("Max retries exceeded") from err
        return self._creds


def run_case(name, prior_token, id_token, expect_exit, expect_email, expect_source,
             client={"installed": {}}, argv=(), account="", read="token.json", inspect=None):
    """One consent, faked. `account` sets GAPI_ACCOUNT, `read` names the token file checked,
    and `inspect` is called with the checkout's directory before it is removed."""
    ASKED.clear()
    saved_argv, sys.argv = sys.argv, ["auth.py", *argv]
    if account:
        os.environ["GAPI_ACCOUNT"] = account
    d = tempfile.mkdtemp(dir=SCRATCH)
    shutil.copy(SRC, os.path.join(d, "auth.py"))
    shutil.copy(GAUTH, os.path.join(d, "gauth.py"))
    json.dump(client, open(os.path.join(d, "client_secret.json"), "w"))
    tok = os.path.join(d, "token.json")
    if prior_token is not None:
        json.dump(prior_token, open(tok, "w"))
        os.chmod(tok, 0o600)

    sys.path.insert(0, d)
    sys.modules.pop("auth", None)
    sys.modules.pop("gauth", None)
    auth = importlib.import_module("auth")
    def flow(path, scopes):
        ASKED[:] = list(scopes)
        return FakeFlow(id_token if id_token in (TIMED_OUT, OFFLINE) else FakeCreds(id_token))

    auth.InstalledAppFlow = type("F", (), {"from_client_secrets_file": staticmethod(flow)})
    auth.build = stub_build()      # the post-consent probe must not reach the network

    code = 0
    try:
        auth.main()
    except SystemExit as e:
        code = 1 if e.code else 0
        SAID[:] = [str(e.code)]
    finally:
        sys.argv = saved_argv
        os.environ.pop("GAPI_ACCOUNT", None)
        sys.path.remove(d)
        sys.modules.pop("auth", None)
        sys.modules.pop("gauth", None)

    if inspect:
        inspect(d)
    tok = os.path.join(d, read)
    got = json.load(open(tok)) if os.path.exists(tok) else {}
    mode = oct(os.stat(tok).st_mode & 0o777) if os.path.exists(tok) else "-"
    ok = (
        code == expect_exit
        and got.get("email") == expect_email
        and got.get("email_source") == expect_source
        and (mode == "0o600" or not got)
    )
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    print(f"        exit={code} email={got.get('email')!r} "
          f"source={got.get('email_source')!r} mode={mode}")
    if not ok:
        fails.append(name)
    shutil.rmtree(d, ignore_errors=True)


print("=== auth.py branches (faked flow) ===")
# A Web client gets as far as the consent and dies on a redirect-URI mismatch that
# names nothing, so it is refused here instead – the type is in the JSON's one key.
run_case("a Web client is refused before the flow starts",
         None, jwt("a@b.de"), 1, None, None, client={"web": {}})
run_case("an unreadable client JSON is refused too",
         None, jwt("a@b.de"), 1, None, None, client=[])
run_case("fresh auth, id_token present",
         None, jwt("a@b.de"), 0, "a@b.de", "id_token")
run_case("re-auth, same account",
         {"email": "a@b.de", "email_source": "id_token"}, jwt("a@b.de"), 0, "a@b.de", "id_token")
run_case("re-auth, different account -> token.json kept",
         {"email": "a@b.de", "email_source": "id_token"}, jwt("evil@corp.com"), 0,
         "a@b.de", "id_token")
run_case("and the other account kept beside it, under its own address",
         {"email": "a@b.de", "email_source": "id_token"}, jwt("evil@corp.com"), 0,
         "evil@corp.com", "id_token", read="token.evil@corp.com.json")
run_case("the account a re-consent offers first is the token's own",
         {"email": "a@b.de", "email_source": "id_token"}, jwt("a@b.de"), 0, "a@b.de", "id_token")
ok = FakeFlow.last_kwargs.get("login_hint") == "a@b.de"
print(f"  {'ok  ' if ok else 'FAIL'} through a login hint  {FakeFlow.last_kwargs}")
if not ok:
    fails.append("login hint on re-consent")
run_case("a first consent offers no account – there is none to offer", None, jwt("a@b.de"),
         0, "a@b.de", "id_token")
ok = "login_hint" not in FakeFlow.last_kwargs
print(f"  {'ok  ' if ok else 'FAIL'} so it passes no hint  {FakeFlow.last_kwargs}")
if not ok:
    fails.append("no login hint on a first consent")
run_case("no id_token returned -> keep prior, do not blank",
         {"email": "a@b.de", "email_source": "id_token"}, None, 0, "a@b.de", "inferred")
run_case("inferred -> attested upgrade",
         {"email": "a@b.de", "email_source": "inferred"}, jwt("a@b.de"), 0, "a@b.de", "id_token")
# An unattended run must end rather than wait forever for a browser nobody opened,
# and a run that ends that way must leave the working token alone.
run_case("a consent nobody completes times out, token untouched",
         {"email": "a@b.de", "email_source": "id_token"}, TIMED_OUT, 1, "a@b.de", "id_token")

run_case("a token exchange that finds no network ends in a line, token untouched",
         {"email": "a@b.de", "email_source": "id_token"}, OFFLINE, 1, "a@b.de", "id_token")
said = SAID[0] if SAID else ""
ok = ("cannot resolve oauth2.googleapis.com" in said and "nothing was changed" in said
      and "Traceback" not in said)
print(f"  {'ok  ' if ok else 'FAIL'} naming the host, and that nothing changed"
      f"  {said.strip().splitlines()[0] if said.strip() else 'silent'}")
if not ok:
    fails.append("naming the host, and that nothing changed")

check_timeout = FakeFlow.last_kwargs.get("timeout_seconds")
print(f"  {'ok  ' if check_timeout else 'FAIL'} the consent wait is bounded, not open-ended"
      f"  timeout_seconds={check_timeout}")
if not check_timeout:
    fails.append("the consent wait is bounded, not open-ended")


def asked(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}  {detail}")
    if not ok:
        fails.append(name)


# A consent grants exactly what it asks for, so asking for the defaults alone would take
# back a broader scope the token was granted before.
broad = {"email": "a@b.de", "email_source": "id_token", "scopes": [DRIVE]}
run_case("re-auth of a token holding more than the defaults", broad, jwt("a@b.de"), 0,
         "a@b.de", "id_token")
asked("the re-consent asks for what the token already holds, so it never narrows",
      DRIVE in ASKED and DRIVE + ".readonly" in ASKED, str(ASKED))
run_case("re-auth with --scripts", broad, jwt("a@b.de"), 0, "a@b.de", "id_token",
         argv=["--scripts"])
asked("--scripts adds the Apps Script scope to the rest",
      SCRIPTS in ASKED and DRIVE in ASKED, str(ASKED))
run_case("fresh auth without --scripts", None, jwt("a@b.de"), 0, "a@b.de", "id_token")
asked("the Apps Script scope is opt-in, and so is drive.file",
      SCRIPTS not in ASKED and DRIVE + ".file" not in ASKED, str(ASKED))
run_case("a mistyped option is refused before any consent", None, jwt("a@b.de"), 1, None, None,
         argv=["--script"])
asked("naming the options there are",
      not ASKED and all(o in (SAID[0] if SAID else "") for o in ("--scripts", "--files")),
      SAID[0] if SAID else "")
run_case("re-auth with --files", None, jwt("a@b.de"), 0, "a@b.de", "id_token",
         argv=["--files"])
asked("--files adds drive.file beside the read-only Drive scope, and only when named",
      DRIVE + ".file" in ASKED and DRIVE + ".readonly" in ASKED and SCRIPTS not in ASKED,
      str(ASKED))

print("\n=== auth.py: a second account, GAPI_ACCOUNT ===")
SEEN = {}


def look(d):
    SEEN.clear()
    SEEN.update({f: json.load(open(os.path.join(d, f))) for f in os.listdir(d)
                 if f.endswith(".json") and f != "auth.json"})


first = {"email": "a@b.de", "email_source": "id_token", "token": "first"}
run_case("a second account gets a token of its own", first, jwt("c@b.de"), 0, "c@b.de",
         "id_token", account="c@b.de", read="token.c@b.de.json", inspect=look)
asked("leaving the first account's token as it was",
      SEEN.get("token.json", {}).get("token") == "first", str(SEEN.get("token.json")))
asked("Google offers the account GAPI_ACCOUNT names first, through a login hint",
      FakeFlow.last_kwargs.get("login_hint") == "c@b.de", str(FakeFlow.last_kwargs))
run_case("a consent landing on another account than GAPI_ACCOUNT names keeps that account",
         first, jwt("x@b.de"), 0, "x@b.de", "id_token", account="c@b.de",
         read="token.x@b.de.json", inspect=look)
asked("writing nothing for the named one, and leaving the first as it was",
      "token.c@b.de.json" not in SEEN and SEEN.get("token.json", {}).get("token") == "first",
      str(sorted(SEEN)))
run_case("the default token's own account re-consents into token.json", first, jwt("a@b.de"),
         0, "a@b.de", "id_token", account="a@b.de")
given = os.path.join(SCRATCH, "client_secret_42.apps.googleusercontent.com.json")
with open(given, "w") as f:
    json.dump({"installed": {"project_id": "theirs"}}, f)
run_case("a client named under GAPI_ACCOUNT becomes that account's own", first, jwt("c@b.de"),
         0, "c@b.de", "id_token", account="c@b.de", read="token.c@b.de.json", argv=[given],
         inspect=look)
asked("leaving the default client as it was",
      SEEN.get("client_secret.c@b.de.json", {}).get("installed", {}).get("project_id")
      == "theirs" and SEEN.get("client_secret.json") == {"installed": {}},
      str({k: v for k, v in SEEN.items() if k.startswith("client")}))
run_case("an address that is none is refused before any consent", None, jwt("a@b.de"), 1,
         None, None, account="../x")
asked("saying why", not ASKED and "no email address" in SAID[0], SAID[0][:60])

print("\n=== auth.py: adopting the downloaded client ===")


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + str(detail)) if detail else ''}")
    if not cond:
        fails.append(name)


def fresh_auth(home):
    """Import auth.py with HOME pointed at a throwaway tree – DOWNLOADS is resolved
    at import, so it has to be set before, not after."""
    d = tempfile.mkdtemp(dir=SCRATCH)
    shutil.copy(SRC, os.path.join(d, "auth.py"))
    shutil.copy(GAUTH, os.path.join(d, "gauth.py"))
    os.environ["HOME"] = home
    sys.path.insert(0, d)
    sys.modules.pop("auth", None)
    sys.modules.pop("gauth", None)
    mod = importlib.import_module("auth")
    sys.path.remove(d)
    return mod, d


real_home = os.environ.get("HOME", "")
try:
    home = tempfile.mkdtemp(dir=SCRATCH)
    dl = os.path.join(home, "Downloads")
    os.makedirs(dl)
    one = os.path.join(dl, "client_secret_111-aaa.apps.googleusercontent.com.json")
    json.dump({"installed": {}}, open(one, "w"))

    mod, d = fresh_auth(home)
    dest = os.path.join(d, "client_secret.json")
    check("a single download is taken without being asked for",
          mod.adopt_client(dest) and os.path.exists(dest))
    check("and tightened to 600 – Downloads is world-readable",
          oct(os.stat(dest).st_mode & 0o777) == "0o600",
          oct(os.stat(dest).st_mode & 0o777))

    # Replacing a botched client is the repair; losing the old one costs a trip
    # back to the Console.
    mod.adopt_client(dest)
    check("replacing keeps the previous client as .bak", os.path.exists(dest + ".bak"))

    two = os.path.join(dl, "client_secret_222-bbb.apps.googleusercontent.com.json")
    json.dump({"installed": {}}, open(two, "w"))
    try:
        mod.adopt_client(os.path.join(d, "other.json"))
        check("several downloads are refused, never guessed between", False, "no exit")
    except SystemExit as e:
        check("several downloads are refused, never guessed between",
              "name one" in str(e) and one in str(e) and two in str(e))

    mod.DOWNLOADS = os.path.join(home, "nothing")
    check("nothing to take reports back, so main() can explain",
          mod.adopt_client(os.path.join(d, "third.json")) is False)

    try:
        mod.adopt_client(dest, given=os.path.join(home, "nope.json"))
        check("a named file that is not there is refused", False, "no exit")
    except SystemExit:
        check("a named file that is not there is refused", True)

    # Consent succeeds whether or not the project has the APIs turned on, so the
    # 403 otherwise arrives at first real use. Measured live: an enabled API
    # answers 404 to a probe for an id that cannot exist.
    def warned(build, scripts=False):
        mod.build = build
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            mod.warn_disabled_apis(None, scripts=scripts)
        return buf.getvalue()

    check("Apps Script is probed only for a token that asked for it",
          warned(stub_build(disabled=("script",))) == "")
    out = warned(stub_build(disabled=("script",)), scripts=True)
    check("and then a project without the API is told at setup",
          "Apps Script API is not enabled" in out and "script-*" in out,
          out.strip().splitlines()[1][:70] if out.strip() else "silent")
    # Google's answer to the create probe while the account-level switch is off, measured.
    out = warned(stub_build(err=http_error(
        403, "User has not enabled the Apps Script API. Enable it by visiting "
             "https://script.google.com/home/usersettings then retry. If you enabled this "
             "API recently, wait a few minutes for the action to propagate to our systems "
             "and retry.")), scripts=True)
    check("the account's own Apps Script switch is named apart from the project's",
          "switched off for this account" in out and "usersettings" in out,
          out.strip().splitlines()[0][:70] if out.strip() else "silent")

    out = warned(stub_build(disabled=("sheets",)))
    check("a disabled API is named during setup, not at first use",
          "Sheets API is not enabled" in out and "console.cloud.google.com" in out,
          out.strip().splitlines()[-1][:70] if out.strip() else "silent")
    check("both are probed, so the second one is not missed",
          "Docs API is not enabled" in warned(stub_build(disabled=("docs",))))
    out = warned(stub_build(disabled=("drive",)))
    check("Drive is probed too, and its warning names only what needs it",
          "Drive API is not enabled" in out and "file chip" in out
          and "first use" not in out, out.strip().splitlines()[1][:70] if out.strip() else "silent")
    check("an enabled API stays silent", warned(stub_build()) == "")
    # Measured against Drive: no scope answers 403 before the service check runs,
    # so a bare status match would send the caller to the wrong Console page.
    check("a scope 403 is not mistaken for a disabled API",
          warned(stub_build(err=http_error(
              403, "Request had insufficient authentication scopes."))) == "")
    check("a probe that fails outright cannot fail the authorization",
          warned(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network down"))) == "")
finally:
    if real_home:
        os.environ["HOME"] = real_home
    sys.modules.pop("auth", None)
    sys.modules.pop("gauth", None)

# Read from the source, since importing auth.py has side effects this file works around above.
import ast  # noqa: E402

scopes = next(ast.literal_eval(node.value) for node in ast.parse(open(SRC).read()).body
              if isinstance(node, ast.Assign)
              and any(getattr(t, "id", None) == "SCOPES" for t in node.targets))
check("the Drive scope stays read-only – writing file chips needs it, and nothing here needs more",
      "https://www.googleapis.com/auth/drive.readonly" in scopes
      and "https://www.googleapis.com/auth/drive" not in scopes, str(scopes))

print("\nFAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
