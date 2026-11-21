import pytest

from app.domain.enums import PageMethod, Readability, ValidationCode
from app.services.text_extraction import extract_and_assess, ocr_available, text_quality
from tests.conftest import FakeOCR
from tests.fixtures import pdfs


def run(data, enable_ocr=True, ocr=None):
    return extract_and_assess(data, enable_ocr=enable_ocr, ocr=ocr, languages="eng", dpi=100,
                              page_timeout=30, min_chars=30)


def test_quality_heuristic():
    assert text_quality("") == 0
    assert text_quality("Amount due 125.50 CAD by November 20 for account 4410") > 0.6
    assert text_quality("@@@ ### $$$ %%% ^^^ &&&") < 0.5


def test_text_layer_pdf_is_readable_without_ocr():
    ocr = FakeOCR()
    r = run(pdfs.text_pdf(2), ocr=ocr)
    assert r.readability == Readability.READABLE and not r.ocr_used and ocr.calls == 0
    assert all(p.method == PageMethod.TEXT_LAYER for p in r.pages)


def test_scanned_pdf_uses_ocr():
    ocr = FakeOCR()
    r = run(pdfs.scanned_pdf(2), ocr=ocr)
    assert r.readability == Readability.READABLE and r.ocr_used and ocr.calls == 2
    assert all(p.method == PageMethod.OCR and p.ocr_confidence == 0.93 for p in r.pages)


def test_scanned_pdf_without_ocr_is_ocr_required_not_invalid():
    r = run(pdfs.scanned_pdf(1), enable_ocr=False)
    assert r.readability == Readability.OCR_REQUIRED and r.code == ValidationCode.OCR_REQUIRED


def test_blank_pages():
    r = run(pdfs.blank_pdf(2), ocr=FakeOCR())
    assert r.code == ValidationCode.EMPTY_DOCUMENT and all(p.is_blank for p in r.pages)


def test_mixed_pdf_without_ocr_is_partial():
    r = run(pdfs.mixed_pdf(), enable_ocr=False)
    assert r.readability == Readability.PARTIALLY_READABLE
    assert [p.method for p in r.pages] == [PageMethod.TEXT_LAYER, PageMethod.NONE]


def test_garbage_ocr_is_unreadable():
    r = run(pdfs.scanned_pdf(1), ocr=FakeOCR(text="~~ || ..", conf=0.1))
    assert r.readability == Readability.UNREADABLE and r.code == ValidationCode.UNREADABLE_DOCUMENT


def test_ocr_failure_is_contained():
    class Broken:
        def ocr_image(self, *a):
            raise RuntimeError("tesseract crashed")
    r = run(pdfs.scanned_pdf(1), ocr=Broken())
    assert r.pages[0].note.startswith("OCR failed")


@pytest.mark.skipif(not ocr_available(), reason="Tesseract not installed")
def test_real_tesseract_reads_scanned_page():
    from app.services.text_extraction import TesseractOCR

    r = run(pdfs.scanned_pdf(1), ocr=TesseractOCR())
    assert r.readability == Readability.READABLE
    assert "Amount" in r.pages[0].text and r.pages[0].ocr_confidence > 0.5
