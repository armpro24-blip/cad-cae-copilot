"""Print a self-contained HTML page to PDF with the browser already on the machine."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_NAMES = ("chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "msedge",
          "microsoft-edge")
_PATHS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)


class PdfUnavailable(RuntimeError):
    """No PDF was made; the message says what to do."""


def find_browser() -> str | None:
    named = os.environ.get("AIENG_BROWSER")
    if named:
        return named
    return next((p for p in map(shutil.which, _NAMES) if p), None) or next(
        (p for p in map(os.path.expandvars, _PATHS) if Path(p).is_file()), None)


def _pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


def html_to_pdf(html: str) -> bytes:
    """The page as PDF. Lines left over for a last page go onto the page before it, in smaller print.

    A text that could be one page may be printed smaller than a long one, down to about 8 pt."""
    pdf = _printed(html)
    for zoom in {2: (.88, .8), 3: (.88,), 4: (.88,)}.get(_pages(pdf), ()):
        smaller = _printed(html.replace("</head>", f"<style>@media print {{ body {{ zoom: {zoom} }} }}</style></head>", 1))
        if 0 < _pages(smaller) < _pages(pdf):
            return smaller
    return pdf


def _printed(html: str) -> bytes:
    browser = find_browser()
    if browser is None:
        raise PdfUnavailable(
            "A PDF needs Chrome, Edge or Chromium on this machine (or AIENG_BROWSER set to one). "
            "The HTML report can also be printed to PDF from any browser.")
    # The browser can hold its profile for a moment after it exits.
    with tempfile.TemporaryDirectory(prefix="aieng_pdf_", ignore_cleanup_errors=True) as tmp:
        page, out = Path(tmp) / "page.html", Path(tmp) / "page.pdf"
        page.write_text(html, "utf-8")
        try:
            done = subprocess.run(
                [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-extensions",
                 f"--user-data-dir={Path(tmp) / 'profile'}", "--no-pdf-header-footer",
                 f"--print-to-pdf={out}", page.as_uri()],
                capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PdfUnavailable(f"The browser could not print the report: {exc}") from exc
        if not out.is_file() or not out.stat().st_size:
            detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise PdfUnavailable(f"The browser wrote no PDF (exit {done.returncode}). {detail[-1] if detail else ''}")
        return out.read_bytes()
