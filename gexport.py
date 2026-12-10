"""Exporting as the editor prints, the part gsheets and gdocs share.

Both editors answer an export URL with a PDF over the CLI's OAuth token, throttled apart
from the API's quota. Each CLI builds its own URL and parameters (REFERENCE.md, "Exporting
a tab"); the download, its waits, the page count and the PNG through Quick Look live here.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import gversions
from gauth import ToolError, human_size

# The export endpoint throttles on its own, apart from the API's quota: measured, two to five
# exports back to back draw an HTTP 429, which lifts within about 15 seconds, while one export
# every 5 seconds never drew it. These waits outlast that window.
EXPORT_WAITS = (5, 10, 15)

# Quick Look ships with macOS and renders a PDF's first page crisply at any size, measured,
# where `sips` only enlarges a 72 dpi raster. The width suits a model's image input.
QLMANAGE = "/usr/bin/qlmanage"
PNG_WIDTH = 2000


def download(url, params, missing=None):
    """The PDF at `url` – the bytes – waiting out an HTTP 429 and saying so on stderr.

    `missing` is the refusal for an HTTP 400, which is how the endpoint answers a part of
    the file that does not exist – an unknown revision, measured.
    """
    session = gversions.oauth_session()
    for wait in EXPORT_WAITS + (None,):
        resp = session.get(url, params=params, timeout=60)
        if resp.status_code != 429 or wait is None:
            break
        print(f"export: Google is throttling exports (HTTP 429) – waiting {wait}s, then "
              f"retrying", file=sys.stderr)
        time.sleep(wait)
    if resp.status_code == 429:
        raise ToolError(f"export: Google still throttled exports after {sum(EXPORT_WAITS)}s "
                        f"of waiting (HTTP 429). It lifted within about 15 seconds of a "
                        f"pause when measured, so leave a few seconds between exports")
    if resp.status_code == 400 and missing:
        raise ToolError(missing)
    kind = resp.headers.get("content-type", "")
    if resp.status_code != 200 or not kind.startswith("application/pdf"):
        raise ToolError(f"export: the download answered HTTP {resp.status_code} with "
                        f"{kind or 'no content type'}, not a PDF")
    return resp.content


def kind_of(path):
    """The format a path asks for – refused before any download, which is throttled."""
    kind = os.path.splitext(path)[1].lower()
    if kind not in (".pdf", ".png"):
        raise ToolError(f"export: {path} should end in .pdf or .png, which picks the format")
    if kind == ".png":
        require_quick_look()
    return kind


def save(target, path, data):
    """Write the export to `path` as its suffix asks, and say so as both CLIs do."""
    kind = kind_of(path)
    pages = pdf_pages(data)
    try:
        if kind == ".png":
            write_whole(path, lambda part: png_from_pdf(data, part))
        else:
            write_whole(path, lambda part: write_bytes(part, data))
    except OSError as err:
        raise ToolError(f"export: cannot write {path} – {err.strerror or err}")
    count = f", {pages} page(s)" if kind == ".pdf" and pages else ""
    print(f"exported {target} to {path}{count}, {human_size(os.path.getsize(path))}")
    if kind == ".png" and pages > 1:
        print(f"only the first of {pages} pages is in the PNG – a .pdf holds them all",
              file=sys.stderr)


def pdf_pages(data):
    """How many pages a PDF holds, counted off its page objects – 0 if none can be read.

    Google writes them uncompressed, so they can be counted without a PDF library.
    """
    return len(re.findall(rb"/Type\s*/Page[^s]", data))


def require_quick_look():
    """Refuse a PNG where Quick Look is missing – before the download, which is throttled."""
    if not os.path.exists(QLMANAGE):
        raise ToolError("export: a PNG needs macOS's Quick Look, which this system lacks – "
                        "write a .pdf instead, which Claude reads directly")


def png_from_pdf(data, path):
    """Render a PDF's first page as a PNG at `path`, through macOS's Quick Look."""
    require_quick_look()
    with tempfile.TemporaryDirectory() as scratch:
        pdf = os.path.join(scratch, "export.pdf")
        write_bytes(pdf, data)
        try:
            subprocess.run([QLMANAGE, "-t", "-s", str(PNG_WIDTH), "-o", scratch, pdf],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except subprocess.TimeoutExpired as err:
            raise ToolError("export: Quick Look did not finish rendering within 60 seconds – "
                            "write a .pdf instead, which Claude reads directly") from err
        # Quick Look exits 0 whether or not it rendered, so the file is the only evidence.
        rendered = pdf + ".png"
        if not os.path.exists(rendered):
            raise ToolError("export: Quick Look rendered no PNG from the PDF – write a .pdf "
                            "instead, which Claude reads directly")
        shutil.move(rendered, path)


def write_bytes(path, data):
    """Write `data` to `path`, replacing whatever was there."""
    with open(path, "wb") as f:
        f.write(data)


def write_whole(path, write):
    """Have `write(part)` fill a sibling of `path`, then move that into place in one step.

    A failure partway – a full disk, say – then leaves a file already at `path` as it
    was, rather than cut short, and takes the sibling away with it.
    """
    part = f"{path}.part"
    try:
        write(part)
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
