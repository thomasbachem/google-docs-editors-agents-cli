#!/usr/bin/env python3
"""One-time (re-)authorization for gsheets: opens a browser consent for the
"Sheets CLI" OAuth client and stores the refresh token in token.json.

    python3 auth.py [--scripts] [--files] [path-to-the-downloaded-client-json]

GAPI_ACCOUNT=<address> before it consents another Google account, Google offering
that one first, into token.<address>.json beside token.json – README, "A second
account". Whichever account the consent picks keeps its own token.

Scopes: spreadsheets and documents (read/write the contents of sheets and
docs), drive.readonly, plus openid + userinfo.email, which are identity-only and
exist so the tools can report which Google account they act as. --scripts adds
script.projects for `gsheets script-*`, opt-in because a token carrying it can
rewrite the code that runs inside any spreadsheet the account can edit. --files
adds drive.file for `copy`, `rename`, `trash` and `untrash`, opt-in because a
token carrying it can make files, and rename the ones it made or move them into
the bin.

A re-consent keeps every scope the current token holds, so it only ever adds –
an option need not be repeated, and a token granted more than the defaults
keeps it. Narrowing one takes deleting token.json first.

drive.readonly is there for Drive file chips: writing one makes Google read the
linked file, which it refuses without a Drive scope, and drive.file does not
reach a file made in the editor (both measured – REFERENCE.md, "Smart chips").
Read-only, by Google's description, the token can see every file in the account
but delete, move or share none; with --files it can also make files, and rename or
bin the ones it made.
"""

import base64
import glob
import json
import os
import shutil
import sys

# Google returns a scope string that differs from the one requested once openid
# is involved; without this oauthlib aborts the flow with "Scope has changed".
os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"

# gauth before anything of Google's – it hides the warnings they print on import
import gauth  # noqa: E402
from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError  # noqa: E402
from googleapiclient.discovery import build  # noqa: E402
from googleapiclient.errors import HttpError  # noqa: E402

DOWNLOADS = os.path.join(os.path.expanduser("~"), "Downloads")
# Google's own name for a downloaded OAuth client, so this matches little else.
CLIENT_GLOB = "client_secret_*.apps.googleusercontent.com.json"
# Well formed and cannot exist – a probe, not a lookup.
NO_SUCH_ID = "1" + "A" * 43
# Long enough for a real person to switch accounts and read a consent screen, short
# enough that an unattended run ends rather than waiting for a browser nobody opened.
CONSENT_TIMEOUT = 600
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive.readonly",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]
# Asked for only when named – see the module docstring.
OPTIONAL = {"--scripts": "https://www.googleapis.com/auth/script.projects",
            "--files": "https://www.googleapis.com/auth/drive.file"}


def email_from_id_token(raw):
    """Read the email claim out of the id_token JWT.

    Signature verification is skipped deliberately: this token came straight
    from Google's token endpoint over TLS in the flow we just ran, so there is
    no untrusted party in between.
    """
    if not raw:
        return ""
    try:
        payload = raw.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email", "")
    except Exception:
        return ""


def adopt_client(dest, given=""):
    """Put the downloaded client JSON in place, and say which file was taken.

    Google names it after the client id and drops it in Downloads, which makes
    moving it the fiddliest step of the setup and the only one that is pure file
    shuffling. False means there was nothing to take, so the caller can explain.
    """
    if given:
        if not os.path.isfile(given):
            sys.exit(f"no such file: {given}")
        source = given
    else:
        # Newest first: re-downloading after a botched client is the common repair,
        # and the freshest file is the one that repair produced.
        found = sorted(glob.glob(os.path.join(DOWNLOADS, CLIENT_GLOB)),
                       key=os.path.getmtime, reverse=True)
        if not found:
            return False
        if len(found) > 1:
            sys.exit(f"several downloaded OAuth clients in {DOWNLOADS} – name one:\n"
                     + "\n".join(f"  python3 auth.py {p}" for p in found))
        source = found[0]
    if os.path.exists(dest):
        # Replacing a working client is how a botched one gets repaired; losing the
        # old one in the process would cost a trip back to the Console.
        shutil.copyfile(dest, dest + ".bak")
        os.chmod(dest + ".bak", 0o600)
        print(f"kept the previous client as {dest}.bak")
    shutil.copyfile(source, dest)
    os.chmod(dest, 0o600)   # it came from Downloads, where it is world-readable
    print(f"took {source}\n  -> {dest} (mode 600)")
    return True


def warn_disabled_apis(creds, scripts=False):
    """Say which API is off while the caller is still doing setup.

    Enabling one and forgetting the other is easy, and consent succeeds either
    way – scopes are granted independently of what the project has turned on – so
    the 403 otherwise lands at first real use, inside whatever the caller was
    actually doing. Asking for an id that cannot exist settles it in one call each.

    Both branches were measured against the live API, by turning the Docs API off
    in the project and back on. Enabled answers "HTTP 404: Requested entity was not
    found."; disabled answers 403 "Google Docs API has not been used in project N
    before or it is disabled", carrying the URL that switches it on. Either state
    took effect within seconds, so a probe run right after setup is not too early.

    Matching on that text rather than on the 403 is deliberate: a token missing the
    scope answers 403 too, with "Request had insufficient authentication scopes",
    and calling that a disabled API would send the caller to the wrong Console page.
    If Google ever rewords this, the check goes quiet rather than wrong – the 403 at
    first use is then what it always was.

    Drive's answers were measured too: enabled, "HTTP 404: File not found: …";
    disabled, "Google Drive API has not been used in project N before or it is
    disabled". Only a Drive file chip might need it, so that warning says so
    rather than condemning the tools.
    """
    probes = [
        ("Sheets", ("sheets", "v4"), lambda s: s.spreadsheets().get(spreadsheetId=NO_SUCH_ID),
         "gsheets will fail on first use"),
        ("Docs", ("docs", "v1"), lambda s: s.documents().get(documentId=NO_SUCH_ID),
         "gdocs will fail on first use"),
        ("Drive", ("drive", "v3"), lambda s: s.files().get(fileId=NO_SUCH_ID),
         "`copy`, `rename`, `trash` and `untrash` will fail, and writing a Drive file chip through "
         "`batch` may – not measured with the API off"),
    ]
    if scripts:
        # A create, not a get: a get for an id that cannot exist is refused as malformed
        # (400) before the account's own switch is looked at, so it stays silent with the
        # switch off. A create bound to a file that cannot exist answers 403 naming the
        # switch while it is off, and 400 once it is on, creating nothing (measured
        # 2026-12-10).
        probes.append(("Apps Script", ("script", "v1"),
                       lambda s: s.projects().create(
                           body={"title": "probe", "parentId": NO_SUCH_ID}),
                       "`gsheets script-*` will fail on first use"))
    for name, version, ask, fails in probes:
        try:
            ask(build(*version, credentials=creds)).execute()
        except HttpError as err:
            text = str(err)
            if "has not been used in project" in text or "SERVICE_DISABLED" in text:
                print(f"\nWARNING: the {name} API is not enabled in this project, so\n"
                      f"{fails}. Google says:\n"
                      f"  {gauth.http_error_message(err)}", file=sys.stderr)
            elif "script.google.com/home/usersettings" in text:
                # Apps Script has a second switch, per account rather than per project.
                print(f"\nWARNING: the Apps Script API is switched off for this account, so\n"
                      f"{fails}. Google says:\n"
                      f"  {gauth.http_error_message(err)}", file=sys.stderr)
        except Exception:
            # A probe is not worth failing an authorization that already worked.
            pass


def main():
    options = [a for a in sys.argv[1:] if a.startswith("--")]
    unknown = [o for o in options if o not in OPTIONAL]
    if unknown:
        sys.exit(f"unknown option {unknown[0]} – the ones there are: {', '.join(OPTIONAL)}")
    paths = [a for a in sys.argv[1:] if not a.startswith("--")]
    given = paths[0] if paths else ""
    try:
        name = gauth.chosen_account()
    except gauth.ToolError as err:
        sys.exit(str(err))
    token = gauth.token_path(new=True)
    # A client named for an account is that account's own, the default one left as it is.
    secrets = gauth.for_account(gauth.SECRETS, name) if name and given else gauth.secrets_path()
    if (given or not os.path.exists(secrets)) and not adopt_client(secrets, given):
        sys.exit(
            f"missing {secrets}\n"
            "Create an OAuth client (type: Desktop app) in your Google Cloud project\n"
            f"and download the JSON – see README.md, step 2. It is taken from\n"
            f"{DOWNLOADS} on its own, or name it: python3 auth.py <path>."
        )

    # The one setup mistake with no readable failure: a Web client passes this far
    # and dies mid-consent on a redirect-URI mismatch, which names nothing. Desktop
    # clients key the JSON under "installed", Web ones under "web".
    try:
        kind = next(iter(json.load(open(secrets))), "")
    except (ValueError, OSError) as err:
        sys.exit(f"cannot read {secrets}: {err}\n"
                 "Re-download the client JSON – see README.md, step 2.")
    if kind != "installed":
        sys.exit(
            f"{secrets} is a {kind!r} client, not a Desktop app.\n"
            "run_local_server() below needs the Desktop type: a Web client has no\n"
            "redirect URI for localhost and fails mid-consent with a mismatch that\n"
            "names neither cause nor fix. Create a client of type Desktop app and\n"
            "replace this file – see README.md, step 2."
        )

    previous, held = "", []
    if os.path.exists(token):
        try:
            old = json.load(open(token))
            previous, held = old.get("email", ""), old.get("scopes") or []
        except Exception:
            pass

    # A consent grants exactly what it asks for, so asking for the defaults alone would
    # silently take back whatever else this token holds – a broader Drive scope, say.
    wanted = SCOPES + [OPTIONAL[o] for o in options if OPTIONAL[o] not in SCOPES]
    kept = [s for s in held if s not in wanted]
    scopes = wanted + kept
    if kept:
        print(f"Keeping what this token holds beyond the defaults: {', '.join(kept)}\n"
              f"(delete {token} first to narrow it).")

    # An agent driving this sees the command stop producing output and has to decide
    # whether it hung. Say that the wait is the design, and how long it lasts.
    print(f"Opening browser consent. This waits for you to finish in the browser – up to\n"
          f"{CONSENT_TIMEOUT // 60} minutes. It is not stuck, and nothing is written until you are done.")
    hint = name or previous
    if hint:
        print(f"Google offers {hint} first. Any account picked instead gets a token of its\n"
              f"own, and no other account's token is touched.")

    flow = InstalledAppFlow.from_client_secrets_file(secrets, scopes)
    untouched = (f"{token} is exactly as it was" if os.path.exists(token)
                 else f"no {os.path.basename(token)} was written")
    try:
        # The hint selects that account in Google's chooser, or fills in its address.
        creds = flow.run_local_server(port=0, timeout_seconds=CONSENT_TIMEOUT,
                                      **({"login_hint": hint} if hint else {}))
    except WSGITimeoutError:
        sys.exit(f"\nno consent within {CONSENT_TIMEOUT // 60} minutes, so nothing was changed –\n"
                 f"{untouched}. Re-run when you can finish the browser step. A consent screen\n"
                 f"saying the app is restricted to its organization means this account needs\n"
                 f"a client of its own – README, \"A second account\".")
    except Exception as err:
        # The one call in there that needs the network is the last, trading the
        # consent for a token – so the browser step went through
        dead = gauth.network_failure(err)
        if dead is None:
            raise
        sys.exit(f"\n{dead}\nThe consent went through, but not the token exchange after it, so\n"
                 f"nothing was changed – {untouched}. Re-run once online.")
    email = email_from_id_token(getattr(creds, "id_token", None))
    from_claim = bool(email)

    if email:
        # Each account's token goes in its own file, so a consent landing on another
        # account than the one offered adds that account rather than replacing a token –
        # the existing sheets stay reachable through the one they belong to.
        try:
            target = gauth.token_file(email)
        except gauth.ToolError as err:
            sys.exit(str(err))
        if hint and email.lower() != hint.lower():
            print(f"note: the consent was for {email}, not {hint} – kept as {email}'s "
                  f"token, {hint}'s left as it was.", file=sys.stderr)
    else:
        # No id_token came back, so whose consent this was is unknown: it goes where it
        # was meant to, keeping what we knew rather than blanking it out.
        target, email = token, previous or name
        if email:
            print(f"note: Google returned no email claim – keeping {email} on record.",
                  file=sys.stderr)

    data = json.loads(creds.to_json())
    data["email"] = email  # to_json() drops unknown keys, so it is re-added on refresh too
    data["email_source"] = "id_token" if from_claim else "inferred"
    if os.path.exists(target):
        shutil.copy2(target, target + ".bak")
    # Shared with the CLIs so the atomic write exists once – this copy used to
    # leak its temp file when the dump failed
    gauth.write_token(data, target)

    print(f"token saved to {target}")
    print(f"account: {email or 'unknown (no email claim returned)'}")
    if target != gauth.TOKEN:
        print(f"commands act as it under GAPI_ACCOUNT={email}")
    warn_disabled_apis(creds, scripts=OPTIONAL["--scripts"] in (data.get("scopes") or []))


if __name__ == "__main__":
    main()
