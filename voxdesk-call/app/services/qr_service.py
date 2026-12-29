"""QR codes for call links.

A call link is meant to be printed — on a shop counter, a menu, a poster, a
rickshaw panel. The dashboard has to hand the owner a code they can put on
paper, and that code has to be produced by the server rather than by a
third-party image service: the URL contains the tenant's slug, and sending it
to someone else's API would leak the only thing that protects the link.

The encoder is :mod:`segno` (pure Python, no compiled extensions, no Pillow
dependency for PNG output). It is a hard dependency, declared in
``requirements.txt`` — a link page that silently loses its QR code is a broken
feature, not a degraded one.

Two outputs are offered:

* :func:`call_link_qr_svg` — inline SVG, which is what the dashboard renders. It
  scales without blurring on a retina screen and needs no extra request.
* :func:`call_link_qr_png` — bytes, for anyone printing at a fixed size or
  pasting into a design tool.

Error correction is level **M** (~15% recovery), the level phone cameras expect
from print: it survives a thumbprint, a sticker corner or a photocopy without
pushing the module count so high that the code gets hard to scan at a distance.
"""

from __future__ import annotations

from io import BytesIO

import segno

#: Error-correction level. See the module docstring for why it is M.
QR_ERROR_LEVEL = "m"

#: Drawable quiet zone, in modules. The QR specification asks for 4; printing
#: templates often crop tighter, so 3 is used as a compromise that still scans.
QR_BORDER_MODULES = 3

#: Default pixel size of a PNG export, in pixels per module.
QR_DEFAULT_SCALE = 8


def call_link_url(base_url: str, slug: str) -> str:
    """The public URL of a link, with exactly one slash between the parts.

    ``base_url`` arrives from settings and has historically been written both
    with and without a trailing slash, so it is normalised here instead of at
    every call site.
    """
    if not slug:
        raise ValueError("slug is required to build a call link URL")
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("base_url is required to build a call link URL")
    return f"{base}/c/{slug}"


def call_link_qr_svg(url: str, *, scale: int = QR_DEFAULT_SCALE) -> str:
    """Render ``url`` as a standalone SVG document.

    The returned string is a complete ``<svg>`` element with a ``viewBox``, so
    the caller can size it with CSS and it stays crisp at any zoom level. It is
    generated from the URL only — the matrix is drawn as path data, never as
    text — so it is safe to inline into a page.
    """
    if not url:
        raise ValueError("url is required to render a QR code")
    qr = segno.make(url, error=QR_ERROR_LEVEL)
    buffer = BytesIO()
    qr.save(
        buffer,
        kind="svg",
        scale=float(scale),
        border=QR_BORDER_MODULES,
        dark="#0b1120",
        light="#ffffff",
        xmldecl=False,
        svgclass=None,
        lineclass=None,
        omitsize=True,
    )
    return buffer.getvalue().decode("utf-8")


def call_link_qr_png(url: str, *, scale: int = QR_DEFAULT_SCALE) -> bytes:
    """Render ``url`` as PNG bytes, for print exports and downloads."""
    if not url:
        raise ValueError("url is required to render a QR code")
    qr = segno.make(url, error=QR_ERROR_LEVEL)
    buffer = BytesIO()
    qr.save(
        buffer,
        kind="png",
        scale=scale,
        border=QR_BORDER_MODULES,
        dark="#0b1120",
        light="#ffffff",
    )
    return buffer.getvalue()


def call_link_qr_matrix(url: str) -> list[list[int]]:
    """The raw module matrix (1 = dark, 0 = light), without the quiet zone.

    Kept public because it is what a test can check without parsing SVG, and
    because a future print pipeline (a PDF poster, say) needs the matrix rather
    than a rendered image.
    """
    if not url:
        raise ValueError("url is required to render a QR code")
    qr = segno.make(url, error=QR_ERROR_LEVEL)
    return [[int(bool(cell)) for cell in row] for row in qr.matrix]


__all__ = [
    "QR_BORDER_MODULES",
    "QR_DEFAULT_SCALE",
    "QR_ERROR_LEVEL",
    "call_link_qr_matrix",
    "call_link_qr_png",
    "call_link_qr_svg",
    "call_link_url",
]
