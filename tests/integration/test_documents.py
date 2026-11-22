import json

from sqlalchemy import select

from app.infrastructure.db.models import Document, UsageCounter
from tests.conftest import create_project, upload
from tests.fixtures import pdfs


async def _key(admin_client, **kw):
    return (await create_project(admin_client, **kw))["credentials"]["api_key"]


async def test_upload_text_pdf_sync(admin_client, client):
    key = await _key(admin_client)
    r = await upload(client, key, pdfs.text_pdf(2), "bill.pdf")
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert d["processing_status"] == "completed"
    v = d["validation"]
    assert v["is_valid"] and v["is_readable"] and v["readability"] == "readable"
    assert v["ocr_used"] is False and v["page_count"] == 2 and v["code"] == "OK"
    assert [p["method"] for p in d["pages"]] == ["text_layer", "text_layer"]
    assert [s["stage"] for s in d["stages"]] == ["validation", "text_extraction",
                                                 "classification", "extraction"]
    # no LLM provider configured: the document still completes, LLM stages are skipped
    assert d["stages"][2]["status"] == "skipped"
    assert d["classification"]["error_code"] == "LLM_NOT_CONFIGURED"
    assert d["extracted_data"]["error_code"] == "LLM_NOT_CONFIGURED"


async def test_scanned_pdf_ocr(admin_client, client, state):
    key = await _key(admin_client)
    d = (await upload(client, key, pdfs.scanned_pdf(1))).json()["data"]
    assert d["validation"]["ocr_used"] and d["validation"]["readability"] == "readable"
    assert d["pages"][0]["method"] == "ocr" and d["pages"][0]["ocr_confidence"] == 0.93


async def test_distinct_failure_states(admin_client, client):
    key = await _key(admin_client)
    cases = {
        "PASSWORD_PROTECTED_PDF": pdfs.encrypted_pdf(),
        "INVALID_PDF": b"not a pdf at all",
        "CORRUPTED_PDF": pdfs.corrupted_pdf(),
        "EMPTY_DOCUMENT": pdfs.blank_pdf(1),
    }
    for code, data in cases.items():
        d = (await upload(client, key, data)).json()["data"]
        assert d["processing_status"] == "completed", code
        assert d["validation"]["code"] == code, (code, d["validation"])
        assert d["validation"]["is_readable"] is False


async def test_ocr_override_requires_permission(admin_client, client):
    key = await _key(admin_client)
    r = await upload(client, key, pdfs.scanned_pdf(1), options=json.dumps({"enable_ocr": False}))
    assert r.status_code == 403 and r.json()["error"]["code"] == "OVERRIDE_NOT_ALLOWED"
    key2 = await _key(admin_client, name="Allows OCR override", allowed_overrides=["enable_ocr"])
    d = (await upload(client, key2, pdfs.scanned_pdf(1),
                      options=json.dumps({"enable_ocr": False}))).json()["data"]
    assert d["validation"]["readability"] == "ocr_required"
    assert d["validation"]["code"] == "OCR_REQUIRED"


async def test_size_limit_413(admin_client, client):
    key = await _key(admin_client, settings={"max_file_mb": 1})
    big = pdfs.text_pdf(1) + b"0" * (1024 * 1024 + 1)
    r = await upload(client, key, big)
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_SIZE_EXCEEDED"


async def test_page_limit(admin_client, client):
    key = await _key(admin_client, settings={"max_pages": 2})
    d = (await upload(client, key, pdfs.text_pdf(3))).json()["data"]
    assert d["validation"]["code"] == "PAGE_LIMIT_EXCEEDED"


async def test_original_deleted_by_default_and_kept_when_configured(admin_client, client, state):
    key = await _key(admin_client)
    d = (await upload(client, key, pdfs.text_pdf(1))).json()["data"]
    assert d["stored"] == {"original": False, "text": False}
    files = [p for p in (state.storage.root).rglob("*") if p.is_file()]
    assert files == []

    key2 = await _key(admin_client, name="Keeps files",
                      settings={"store_original": True, "store_text": True})
    d = (await upload(client, key2, pdfs.text_pdf(1))).json()["data"]
    assert d["stored"] == {"original": True, "text": True}
    stored = [p for p in state.storage.root.rglob("*") if p.is_file()]
    assert len(stored) == 2
    for p in stored:   # encrypted at rest by default
        raw = p.read_bytes()
        assert raw.startswith(b"DVE1") and b"%PDF" not in raw and b"Jane" not in raw


async def test_async_processing_and_status_polling(admin_client, client, state):
    key = await _key(admin_client)
    r = await upload(client, key, pdfs.text_pdf(1), processing="async")
    assert r.status_code == 202
    doc_id = r.json()["data"]["document_id"]
    await state.queue.drain()
    s = (await client.get(f"/api/v1/documents/{doc_id}/status",
                          headers={"X-API-Key": key})).json()["data"]
    assert s["processing_status"] == "completed" and s["readability"] == "readable"


async def test_idempotency_key_returns_same_document(admin_client, client):
    key = await _key(admin_client)
    h = {"Idempotency-Key": "upload-123"}
    a = await upload(client, key, pdfs.text_pdf(1), headers=h)
    b = await upload(client, key, pdfs.text_pdf(1), headers=h)
    assert a.status_code == 201 and b.status_code == 200
    assert a.json()["data"]["document_id"] == b.json()["data"]["document_id"]


async def test_extract_fields_and_modes(admin_client, client):
    key = await _key(admin_client)
    d = (await upload(client, key, pdfs.text_pdf(1), extraction_mode="custom",
                      extract_fields='["account number", "due date"]')).json()["data"]
    assert d["extract_fields"] == ["account number", "due date"] and d["extraction_mode"] == "custom"
    r = await upload(client, key, pdfs.text_pdf(1), extraction_mode="custom")
    assert r.status_code == 422
    r = await upload(client, key, pdfs.text_pdf(1), extract_fields='["<script>"]')
    assert r.status_code == 422


async def test_list_get_delete(admin_client, client, db):
    key = await _key(admin_client)
    ids = [(await upload(client, key, pdfs.text_pdf(1))).json()["data"]["document_id"]
           for _ in range(3)]
    page = (await client.get("/api/v1/documents?limit=2", headers={"X-API-Key": key})).json()["data"]
    assert len(page["items"]) == 2 and page["next_cursor"]
    d = (await client.get(f"/api/v1/documents/{ids[0]}", headers={"X-API-Key": key})).json()
    assert d["data"]["document_id"] == ids[0]
    assert (await client.delete(f"/api/v1/documents/{ids[0]}",
                                headers={"X-API-Key": key})).status_code == 200
    assert (await client.get(f"/api/v1/documents/{ids[0]}",
                             headers={"X-API-Key": key})).status_code == 404
    assert len((await db.scalars(select(Document))).all()) == 2


async def test_usage_counts_uploads_and_pages(admin_client, client, db):
    key = await _key(admin_client)
    await upload(client, key, pdfs.text_pdf(3))
    row = (await db.scalars(select(UsageCounter))).one()
    assert row.uploads == 1 and row.pages == 3


async def test_upload_requires_api_key(client):
    r = await client.post("/api/v1/documents/upload",
                          files={"file": ("a.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 401
