"""Chrome's cookies on macOS – the one place these tools reach outside the token.

Naming a version in the editor's history has no API (REFERENCE.md, "Version
history"). The editor does it from the browser's own signed-in session, so
`name-version` borrows that session: it reads Chrome's cookie store, decrypts it
with the key kept in the login Keychain, and hands back a requests session that
authenticates exactly as the signed-in browser does. That is macOS- and
Chrome-specific, and it is deliberately the whole of it, so the one place the
tools step past their OAuth token is one small file a reader can audit.

The cookies are read fresh on every call, decrypted in memory and never written
anywhere; nothing here persists, prints or logs a cookie value. The store is
opened read-only and immutable, so a running Chrome is never disturbed.
"""

import json
import os
import sqlite3
import subprocess
import sys

import gauth
from gauth import ToolError

CHROME = os.path.expanduser("~/Library/Application Support/Google/Chrome")
# Chrome's first profile, borrowed when no profile is recorded as signed in to the
# token's account – the account that profile is signed in as must own or share the file.
DEFAULT_PROFILE = "Default"

# A plain desktop-Chrome user agent, so the editor serves the edit page it serves
# a browser rather than a stripped one a token would get.
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def profile():
    """The profile folder whose session to borrow: the token's account's, else Default.

    Chrome's `Local State` records each profile's account as `user_name` – set
    for a profile signed in without sync too (measured). Matching it to the
    token's account means the name is written as the account the history was
    read as. Anything unreadable falls back to Default, as before this matched.
    """
    try:
        email = str(gauth.token_data().get("email") or "").lower()
        with open(os.path.join(CHROME, "Local State")) as f:
            profiles = json.load(f)["profile"]["info_cache"]
        for folder, info in sorted(profiles.items()):
            if (email and str(info.get("user_name") or "").lower() == email
                    and os.path.isdir(os.path.join(CHROME, folder))):
                return folder
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ToolError):
        pass
    return DEFAULT_PROFILE


def require_supported():
    """Refuse with the reason rather than a traceback where the route cannot run.

    Naming a version is the only command that needs this, and only on the write –
    the listing reads over OAuth and runs anywhere.
    """
    if sys.platform != "darwin":
        raise ToolError(
            "naming a version works only on macOS. The editor's naming has no API, so this "
            "borrows Chrome's own signed-in session, which this tool reads only on macOS. "
            "`versions` lists the names everywhere; naming one is a macOS + Chrome step.")
    folder = profile()
    if not os.path.isdir(os.path.join(CHROME, folder)):
        raise ToolError(
            f"no Chrome '{folder}' profile at {CHROME}. Naming a version borrows Chrome's "
            f"signed-in session, so Chrome must be installed and signed in to the account "
            f"that owns the file.")


def _key():
    """The AES key Chrome encrypts its cookies with, from the login Keychain.

    Read through `security`, so the one macOS permission this touches is the
    Keychain's – granted once with "Always Allow" and silent thereafter.
    """
    try:
        found = subprocess.run(
            ["security", "find-generic-password", "-ws", "Chrome Safe Storage"],
            capture_output=True, text=True, check=True, timeout=60)
    except subprocess.TimeoutExpired as err:
        # With "Always Allow" granted this returns in a blink; a timeout means the
        # Keychain is waiting on a prompt no one can answer – an SSH or headless Mac.
        raise ToolError(
            "reading Chrome's cookie key from the Keychain timed out, which means it is waiting "
            "on a prompt. Run this where you can answer it once and choose Always Allow, or grant "
            "/usr/bin/security access to 'Chrome Safe Storage' in Keychain Access.") from err
    except (OSError, subprocess.CalledProcessError) as err:
        raise ToolError(
            "could not read Chrome's cookie key from the login Keychain. Unlock the login "
            "keychain and choose Always Allow when macOS asks for 'Chrome Safe Storage'.") from err
    from hashlib import pbkdf2_hmac
    return pbkdf2_hmac("sha1", found.stdout.strip().encode(), b"saltysalt", 1003, 16)


def _decrypt(enc, key):
    """One cookie value, or None when it is not the v10/v11 shape this handles.

    macOS Chrome uses AES-128-CBC with a fixed IV of sixteen spaces; newer
    Chrome prepends a 32-byte SHA-256 of the domain, dropped when the plaintext
    is not valid UTF-8. App-bound v20 cookies would not decrypt outside Chrome,
    and the measured profile carries none (REFERENCE.md). A value whose PKCS7
    padding does not check out was sealed with another key, so it is None too,
    rather than garbage sent as a cookie.
    """
    if not enc or enc[:3] not in (b"v10", b"v11"):
        return None
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    dec = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).decryptor()
    try:
        out = dec.update(enc[3:]) + dec.finalize()
    except ValueError:
        return None   # not a whole number of AES blocks
    pad = out[-1] if out else 0
    if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
        return None
    out = out[:-pad]
    try:
        return out.decode()
    except UnicodeDecodeError:
        return out[32:].decode("utf-8", "replace")


def _cookies():
    """Every decrypted cookie the borrowed profile keeps for google.com and its subdomains.

    Each comes as (host, path, name, value, secure, expires), the expiry in Unix
    seconds or None for a session cookie. Partitioned cookies are left out, since
    Chrome sends one only inside another site's page, never to the editor itself.
    The store is opened read-only and immutable, so a copy is never made and a
    running Chrome is never locked out.
    """
    key = _key()
    folder = profile()
    store = os.path.join(CHROME, folder, "Cookies")
    if not os.path.exists(store):
        raise ToolError(f"no cookie store at {store} – is this the right Chrome profile?")
    rows, sealed = [], 0
    try:
        con = sqlite3.connect(f"file:{store}?mode=ro&immutable=1", uri=True)
        try:
            # Chrome counts expiry in microseconds since 1601, 11644473600 seconds before Unix's.
            for host, path, name, enc, secure, expires in con.execute(
                    "SELECT host_key, path, name, encrypted_value, is_secure, "
                    "CASE has_expires WHEN 1 THEN expires_utc / 1000000 - 11644473600 END "
                    "FROM cookies WHERE (host_key = 'google.com' OR host_key LIKE '%.google.com') "
                    "AND top_frame_site_key = ''"):
                sealed += bool(enc) and enc[:3] in (b"v10", b"v11")
                value = _decrypt(enc, key)
                if value is not None:
                    rows.append((host, path, name, value, bool(secure), expires))
        finally:
            con.close()
    except sqlite3.DatabaseError as err:
        # Read without a lock, the store can be caught mid-write by Chrome, and a Chrome
        # far older or newer than the one measured can lay it out differently.
        raise ToolError(
            f"could not read Chrome's cookie store at {store} ({err}). Retry, since Chrome may "
            f"have been writing it – if it fails again, this Chrome keeps its cookies in a shape "
            f"this tool does not know.") from err
    if sealed and not rows:
        # Measured with a wrong key: every value fails its padding check. That is a key
        # problem, not a signed-out profile, and saying so points at the right fix.
        raise ToolError(
            f"none of the {sealed} cookies in Chrome's '{folder}' profile decrypt with the key the "
            f"Keychain holds as 'Chrome Safe Storage', so that key and this cookie store do not "
            f"belong together – a key problem, not a signed-out profile.")
    return rows


def jar(rows):
    """The cookies as a jar that sends each one only where Chrome would.

    Google sets a cookie such as `OSID` on some twenty of its hosts at once, each
    value good only on its own host. Flattened to one value per name, whichever
    host refreshed last won – measured: Docs then received admin.google.com's
    `OSID`, bounced the request through sign-in and ended on a CookieMismatch page.
    Kept by host and path, with expired ones dropped, a request carries what the
    browser's own would. One difference is left: a cookie Chrome keeps for one
    host alone reaches that host's subdomains here too, and the store holds no
    such cookie on google.com or docs.google.com (measured).
    """
    from requests.cookies import RequestsCookieJar, create_cookie
    out = RequestsCookieJar()
    for host, path, name, value, secure, expires in rows:
        out.set_cookie(create_cookie(name, value, domain=host, path=path, secure=secure,
                                     expires=expires))
    return out


def session():
    """A requests session carrying Chrome's google.com cookies and a browser UA.

    The caller uses it to read the edit page's session token and POST the naming
    request – the pair the editor itself sends. Raises ToolError if the signed-in
    session carries none of the cookies that authenticate a request.
    """
    rows = _cookies()
    if not {row[2] for row in rows} & {"SID", "SAPISID", "__Secure-1PSID"}:
        raise ToolError(
            f"Chrome's '{profile()}' profile holds no signed-in Google session. Sign it in to an "
            f"account that can edit the file, then retry.")
    import requests
    http = requests.Session()
    http.cookies = jar(rows)
    http.headers["User-Agent"] = USER_AGENT
    return http
