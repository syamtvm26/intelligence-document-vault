from sqlalchemy import select

from app.infrastructure.db.models import ExtractionSchema
from tests.conftest import create_project
from tests.fakes_llm import FakeClaude, add_claude
from tests.fixtures import pdfs
from tests.integration.test_dashboard import csrf, login

BASE = "/api/v1/admin/schemas"
FIELDS = [{"name": "tenant_name", "type": "string", "required": True},
          {"name": "monthly_rent", "type": "currency"}]


async def test_builtins_seeded_once(admin_client, db):
    r = await admin_client.get(BASE, params={"status": "approved"})
    assert r.status_code == 200
    cats = {s["category"] for s in r.json()["data"]}
    assert {"invoice", "utility_bill", "resume", "bank_statement", "government_id"} <= cats
    assert len(cats) == 12
    await admin_client.get(BASE)
    assert len((await db.scalars(select(ExtractionSchema))).all()) == 12


async def test_create_version_and_approve_flow(admin_client):
    r = await admin_client.post(BASE, json={"category": "lease_agreement", "label": "Lease",
                                            "fields": FIELDS, "approve": False})
    assert r.status_code == 201, r.text
    v1 = r.json()["data"]
    assert v1["version"] == 1 and v1["status"] == "proposed" and v1["source"] == "admin"
    v1 = (await admin_client.post(f"{BASE}/{v1['id']}/approve")).json()["data"]
    assert v1["status"] == "approved" and v1["approved_by"]
    v2 = (await admin_client.post(BASE, json={"category": "lease_agreement", "label": "Lease",
                                              "fields": FIELDS[:1]})).json()["data"]
    assert v2["version"] == 2 and v2["status"] == "approved"
    assert (await admin_client.get(f"{BASE}/{v1['id']}")).json()["data"]["status"] == "inactive"
    r = await admin_client.post(f"{BASE}/{v2['id']}/deactivate")
    assert r.json()["data"]["status"] == "inactive"
    assert (await admin_client.post(f"{BASE}/{v2['id']}/deactivate")).status_code == 409


async def test_invalid_schemas_rejected(admin_client):
    bad = [{"category": "other", "label": "x", "fields": FIELDS},
           {"category": "ok_cat", "label": "x", "fields": [{"name": "Bad Name"}]},
           {"category": "ok_cat", "label": "x", "fields": [{"name": "a_b", "type": "blob"}]}]
    for body in bad:
        r = await admin_client.post(BASE, json=body)
        assert r.status_code == 422, body


async def test_schema_endpoints_need_admin(client):
    assert (await client.get(BASE)).status_code == 401


async def test_new_approved_schema_drives_classification(admin_client, client, state):
    fake = FakeClaude(category="lease_agreement",
                      values={"tenant_name": ("Jane Example", "Customer name: Jane Example",
                                              0.9)})
    state.llm_transport = fake.transport
    await admin_client.post(BASE, json={"category": "lease_agreement", "label": "Lease",
                                        "description": "Residential lease", "fields": FIELDS})
    await add_claude(admin_client)
    key = (await create_project(admin_client))["credentials"]["api_key"]
    r = await client.post("/api/v1/documents/upload", headers={"X-API-Key": key},
                          files={"file": ("l.pdf", pdfs.text_pdf(1), "application/pdf")})
    d = r.json()["data"]
    enum = fake.requests[0]["output_config"]["format"]["schema"]["properties"]["category"]["enum"]
    assert "lease_agreement" in enum and "other" in enum
    assert "Residential lease" in fake.requests[0]["messages"][0]["content"]
    assert d["extracted_data"]["schema"]["category"] == "lease_agreement"
    assert d["extracted_data"]["standard"]["tenant_name"]["value"] == "Jane Example"


async def test_dashboard_schema_pages(client, admin_user):
    await login(client)
    page = await client.get("/admin/schemas")
    assert page.status_code == 200 and "utility_bill" in page.text
    token = csrf(page.text)
    form = await client.get("/admin/schemas/new")
    assert "Fields (JSON)" in form.text
    r = await client.post("/admin/schemas/new", data={
        "csrf_token": token, "category": "lease_agreement", "label": "Lease",
        "description": "", "fields_json": "[not json"})
    assert r.status_code == 422 and "valid JSON" in r.text
    import json
    r = await client.post("/admin/schemas/new", data={
        "csrf_token": token, "category": "lease_agreement", "label": "Lease",
        "description": "", "fields_json": json.dumps(FIELDS)})
    assert r.status_code == 303
    detail = await client.get(r.headers["location"])
    assert "monthly_rent" in detail.text and "proposed" in detail.text   # approve unchecked
    sid = r.headers["location"].split("/")[-1].split("?")[0]
    r = await client.post(f"/admin/schemas/{sid}/approve", data={"csrf_token": token})
    assert r.status_code == 303 and "approved" in (await client.get(r.headers["location"])).text
    r = await client.post(f"/admin/schemas/{sid}/approve", data={"csrf_token": "bad"})
    assert r.status_code == 403
    edit = await client.get(f"/admin/schemas/new?from={sid}")
    assert "New version of Lease" in edit.text and "tenant_name" in edit.text
