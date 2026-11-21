"""Text extraction per page, OCR fallback, and readability scoring."""

from __future__ import annotations

import io
import re
import statistics
from dataclasses import dataclass, field
from typing import Any, Protocol

from pypdf import PdfReader

from app.domain.enums import PageMethod, Readability, ValidationCode

_WORD = re.compile(r"[^\W\d_]{2,}", re.UNICODE)


@dataclass
class PageResult:
    page_no: int
    method: PageMethod
    text: str
    has_text_layer: bool
    is_blank: bool = False
    ocr_confidence: float | None = None
    quality: float = 0.0
    readable: bool = False
    note: str | None = None

    @property
    def chars(self) -> int:
        return len(self.text.strip())

    def as_dict(self, include_text: bool = False) -> dict[str, Any]:
        d = {"page": self.page_no, "method": self.method.value, "has_text_layer":
             self.has_text_layer, "is_blank": self.is_blank, "text_chars": self.chars,
             "ocr_confidence": self.ocr_confidence, "quality_score": round(self.quality, 3),
             "readable": self.readable, "note": self.note}
        if include_text:
            d["text"] = self.text
        return d


@dataclass
class ReadabilityResult:
    readability: Readability
    code: ValidationCode
    message: str
    quality: float
    ocr_used: bool
    pages: list[PageResult] = field(default_factory=list)

    @property
    def is_readable(self) -> bool:
        return self.readability in (Readability.READABLE, Readability.PARTIALLY_READABLE)

    @property
    def text_chars(self) -> int:
        return sum(p.chars for p in self.pages)


class OCREngine(Protocol):
    def ocr_image(self, image: Any, languages: str, timeout: int) -> tuple[str, float | None]: ...


def text_quality(text: str) -> float:
    """0..1 heuristic: enough characters, mostly letters/digits, mostly real words."""
    t = text.strip()
    if not t:
        return 0.0
    non_space = [c for c in t if not c.isspace()]
    alnum = sum(c.isalnum() for c in non_space) / max(len(non_space), 1)
    tokens = t.split()
    words = sum(1 for tok in tokens if _WORD.search(tok)) / max(len(tokens), 1)
    length = min(len(non_space) / 200, 1.0)
    return round(0.35 * length + 0.3 * alnum + 0.35 * words, 4)


class TesseractOCR:
    def ocr_image(self, image: Any, languages: str, timeout: int) -> tuple[str, float | None]:
        import pytesseract

        data = pytesseract.image_to_data(image, lang=languages, timeout=timeout,
                                         output_type=pytesseract.Output.DICT)
        words = [(w, float(c)) for w, c in zip(data["text"], data["conf"], strict=False)
                 if str(w).strip() and float(c) >= 0]
        text = pytesseract.image_to_string(image, lang=languages, timeout=timeout)
        conf = round(statistics.mean(c for _, c in words) / 100, 3) if words else None
        return text, conf


def ocr_available() -> bool:
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _render_page(data: bytes, index: int, dpi: int):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        page = pdf[index]
        image = page.render(scale=dpi / 72).to_pil()
        page.close()
        return image
    finally:
        pdf.close()


def _looks_blank(image) -> bool:
    from PIL import ImageStat

    gray = image.convert("L").resize((200, int(200 * image.height / max(image.width, 1)) or 1))
    stat = ImageStat.Stat(gray)
    return stat.stddev[0] < 3.0


def extract_and_assess(data: bytes, *, enable_ocr: bool, ocr: OCREngine | None, languages: str,
                       dpi: int, page_timeout: int, min_chars: int) -> ReadabilityResult:
    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        reader.decrypt("")
    pages: list[PageResult] = []
    ocr_used = False
    needs_ocr_unavailable = False

    for i, page in enumerate(reader.pages):
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        q = text_quality(raw)
        has_layer = bool(raw.strip())
        if len(raw.strip()) >= min_chars and q >= 0.5:
            pages.append(PageResult(i + 1, PageMethod.TEXT_LAYER, raw, True, quality=q,
                                    readable=True))
            continue

        # Not enough usable text: blank page, scanned page, or garbled text layer.
        try:
            image = _render_page(data, i, dpi if enable_ocr else 50)
        except Exception:
            pages.append(PageResult(i + 1, PageMethod.NONE, raw, has_layer, quality=q,
                                    note="page could not be rendered"))
            continue
        if _looks_blank(image) and len(raw.strip()) < min_chars:
            pages.append(PageResult(i + 1, PageMethod.NONE, raw, has_layer, is_blank=True,
                                    quality=q, note="blank page"))
            continue
        if not enable_ocr or ocr is None:
            needs_ocr_unavailable = True
            pages.append(PageResult(i + 1, PageMethod.NONE, raw, has_layer, quality=q,
                                    note="OCR required" + ("" if enable_ocr else " (disabled)")))
            continue
        try:
            text, conf = ocr.ocr_image(image, languages, page_timeout)
        except Exception as exc:  # timeout or engine failure: keep going, mark the page
            pages.append(PageResult(i + 1, PageMethod.NONE, raw, has_layer, quality=q,
                                    note=f"OCR failed: {type(exc).__name__}"))
            continue
        ocr_used = True
        oq = text_quality(text)
        if conf is not None:
            oq = round(oq * 0.6 + conf * 0.4, 4)
        readable = len(text.strip()) >= min_chars and oq >= 0.5
        pages.append(PageResult(i + 1, PageMethod.OCR, text, has_layer, ocr_confidence=conf,
                                quality=oq, readable=readable,
                                note=None if readable else "low OCR quality"))

    content = [p for p in pages if not p.is_blank]
    if not content:
        return ReadabilityResult(Readability.UNREADABLE, ValidationCode.EMPTY_DOCUMENT,
                                 "Every page is blank", 0.0, ocr_used, pages)
    good = [p for p in content if p.readable]
    quality = round(sum(p.quality for p in content) / len(content), 4)
    ratio = len(good) / len(content)
    if ratio >= 0.9:
        return ReadabilityResult(Readability.READABLE, ValidationCode.OK,
                                 "All content pages are readable", quality, ocr_used, pages)
    if needs_ocr_unavailable and not ocr_used and not good:
        return ReadabilityResult(Readability.OCR_REQUIRED, ValidationCode.OCR_REQUIRED,
                                 "The document is scanned and needs OCR, which is disabled or "
                                 "unavailable", quality, ocr_used, pages)
    if good:
        return ReadabilityResult(Readability.PARTIALLY_READABLE, ValidationCode.OK,
                                 f"{len(good)} of {len(content)} content pages are readable",
                                 quality, ocr_used, pages)
    return ReadabilityResult(Readability.UNREADABLE, ValidationCode.UNREADABLE_DOCUMENT,
                             "No page produced readable text", quality, ocr_used, pages)
