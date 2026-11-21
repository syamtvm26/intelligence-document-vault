"""Generate test PDFs on the fly (no binary fixtures in git)."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas

INVOICE_TEXT = [
    "ACME Utilities Inc. Electricity Bill",
    "Customer name: Jane Example   Account number: 4410-2231",
    "Billing period: October 1 to October 31, 2026",
    "Amount due: 125.50 CAD   Due date: November 20, 2026",
    "Thank you for being a valued customer of our electricity service.",
]


def text_pdf(pages: int = 1, lines: list[str] | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    for n in range(pages):
        y = 720
        for line in (lines or INVOICE_TEXT):
            c.drawString(72, y, line)
            y -= 20
        c.drawString(72, 100, f"Page {n + 1}")
        c.showPage()
    c.save()
    return buf.getvalue()


def blank_pdf(pages: int = 1) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    for _ in range(pages):
        c.showPage()
    c.save()
    return buf.getvalue()


def _font(size: int):
    for name in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def scanned_image(lines: list[str] | None = None) -> Image.Image:
    img = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(img)
    font = _font(40)
    y = 200
    for line in (lines or INVOICE_TEXT):
        draw.text((150, y), line, fill="black", font=font)
        y += 80
    return img


def scanned_pdf(pages: int = 1) -> bytes:
    """Image-only PDF, like a scanner produces: no text layer at all."""
    buf = io.BytesIO()
    imgs = [scanned_image() for _ in range(pages)]
    imgs[0].save(buf, format="PDF", resolution=200, save_all=True, append_images=imgs[1:])
    return buf.getvalue()


def mixed_pdf() -> bytes:
    writer = PdfWriter()
    for data in (text_pdf(1), scanned_pdf(1)):
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def encrypted_pdf(user_password: str = "secret", owner_password: str = "owner") -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(text_pdf(1)))
    writer.encrypt(user_password=user_password, owner_password=owner_password,
                   algorithm="AES-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def javascript_pdf() -> bytes:
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    writer = PdfWriter(clone_from=io.BytesIO(text_pdf(1)))
    action = DictionaryObject({NameObject("/S"): NameObject("/JavaScript"),
                               NameObject("/JS"): TextStringObject("app.alert('hello');")})
    writer._root_object[NameObject("/OpenAction")] = writer._add_object(action)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def corrupted_pdf() -> bytes:
    good = text_pdf(1)
    return good[:20] + b"\x00garbage\xff" * 50 + good[-30:]


def truncated_pdf() -> bytes:
    good = text_pdf(2)
    return good[: len(good) // 3]
