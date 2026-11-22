import re

from tests.conftest import create_project
from tests.fixtures import pdfs
from tests.integration.test_dashboard import csrf, login


async def _console(client, admin_user):
    await login(client)
    page = await client.get("/admin/console")
    assert page.status_code == 200 and "Train document type" in page.text
    return csrf(page.text)


async def test_console_runs_pipeline_for_a_project(admin_client, client, admin_user):
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    r = await client.post("/admin/console", data={"csrf_token": token, "project_id": pid,
                                                  "enable_ocr": "on"},
                          files={"file": ("scan.pdf", pdfs.mixed_pdf(), "application/pdf")})
    assert r.status_code == 200, r.text[:500]
    assert "Readable" in r.text and "text_layer" in r.text and "ocr" in r.text
    assert "Jane Example" in r.text          # text preview shown to the admin
    assert "deleted after processing" in r.text
    again = await client.get("/admin/console")
    assert "scan.pdf" in again.text          # recent runs


async def test_console_shows_invalid_pdf(admin_client, client, admin_user):
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    r = await client.post("/admin/console", data={"csrf_token": token, "project_id": pid},
                          files={"file": ("locked.pdf", pdfs.encrypted_pdf(), "application/pdf")})
    assert "PASSWORD_PROTECTED_PDF" in r.text and "Invalid PDF" in r.text


async def test_console_ocr_switch_off(admin_client, client, admin_user):
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    r = await client.post("/admin/console", data={"csrf_token": token, "project_id": pid},
                          files={"file": ("scan.pdf", pdfs.scanned_pdf(1), "application/pdf")})
    assert "OCR required" in r.text


async def test_console_requires_csrf_and_project(admin_client, client, admin_user):
    await _console(client, admin_user)
    r = await client.post("/admin/console", data={"csrf_token": "bad", "project_id": "x"},
                          files={"file": ("a.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 403
    token = csrf((await client.get("/admin/console")).text)
    r = await client.post("/admin/console", data={"csrf_token": token, "project_id": "prj_nope"},
                          files={"file": ("a.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 422 and "active project" in r.text
    assert re.search("Choose an active project", r.text)


async def test_console_shows_classification_and_fields(admin_client, client, admin_user, state):
    from tests.fakes_llm import FakeClaude, add_claude

    fake = FakeClaude()
    state.llm_transport = fake.transport
    await add_claude(admin_client)
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    r = await client.post("/admin/console", data={
        "csrf_token": token, "project_id": pid, "enable_ocr": "on",
        "enable_classification": "on", "enable_extraction": "on", "store_extraction": "on",
        "extraction_mode": "both", "extract_fields": "due date"},
        files={"file": ("bill.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 200, r.text[:500]
    assert "utility bill" in r.text and "Utility bill" in r.text       # category + schema label
    assert "4410-2231" in r.text and "2026-11-20" in r.text
    assert "as written: November 20, 2026" in r.text
    assert "Custom fields" in r.text and "Standard fields" in r.text
    assert "extraction kept (encrypted)" in r.text


async def test_console_without_provider_explains_skip(admin_client, client, admin_user):
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    page = await client.get("/admin/console")
    assert "No active LLM provider" in page.text
    r = await client.post("/admin/console", data={"csrf_token": token, "project_id": pid,
                                                  "enable_classification": "on",
                                                  "enable_extraction": "on"},
                          files={"file": ("bill.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert "LLM_NOT_CONFIGURED" in r.text and "Add a provider" in r.text


async def test_console_provider_choice(admin_client, client, admin_user, state):
    from tests.fakes_llm import FakeClaude, add_claude

    fake = FakeClaude()
    state.llm_transport = fake.transport
    await add_claude(admin_client, name="Default")
    other = await add_claude(admin_client, name="Haiku", model="claude-haiku-5-5")
    pid = (await create_project(admin_client, "Console Project"))["project"]["id"]
    token = await _console(client, admin_user)
    r = await client.post("/admin/console", data={
        "csrf_token": token, "project_id": pid, "llm_provider_id": other,
        "enable_classification": "on", "enable_extraction": "on"},
        files={"file": ("bill.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 200 and "claude-haiku-5-5" in r.text
    assert {b["model"] for b in fake.requests} == {"claude-haiku-5-5"}
    r = await client.post("/admin/console", data={
        "csrf_token": token, "project_id": pid, "llm_provider_id": "llm_missing"},
        files={"file": ("bill.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert r.status_code == 422
