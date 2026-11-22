import json
import re

from sqlalchemy import select

from app.infrastructure.db.models import ExtractionSchema, TrainingSample
from app.services.agents import postprocess_discovered
from tests.conftest import create_project
from tests.fakes_llm import FakeClaude, add_claude
from tests.fixtures import pdfs
from tests.integration.test_dashboard import csrf, login

TRAIN_SWITCHES = {"enable_classification": "on", "enable_extraction": "on",
                  "store_extraction": "on", "extraction_mode": "both"}


async def _setup(admin_client, client, state, fake=None):
    fake = fake or FakeClaude()
    state.llm_transport = fake.transport
    await add_claude(admin_client)
    pid = (await create_project(admin_client, "Training Project"))["project"]["id"]
    await login(client)
    page = await client.get("/admin/train")
    assert page.status_code == 200 and "Train document type" in page.text
    return fake, pid, csrf(page.text)


async def _train(client, token, pid, **extra):
    return await client.post("/admin/train", data={"csrf_token": token, "project_id": pid,
                                                   **TRAIN_SWITCHES, **extra},
                             files={"file": ("bill.pdf", pdfs.text_pdf(1), "application/pdf")})


def _field_values(html):
    return [json.loads(v.replace("&#34;", '"').replace("&#39;", "'"))
            for v in re.findall(r"name=\"field\" form=\"[a-z-]+\" value='([^']+)'", html)]


async def test_existing_type_shows_three_parts_and_ranked_new_fields(admin_client, client,
                                                                     state, db):
    fake, pid, token = await _setup(admin_client, client, state)
    r = await _train(client, token, pid, extract_fields="due date, closing note")
    assert r.status_code == 200, r.text[:300]
    html = r.text
    assert fake.kinds() == ["classification", "extraction", "field_discovery"]
    # the known field list is sent so the LLM only lists new ones
    assert "account_holder" in fake.requests[2]["messages"][0]["content"]
    assert "1 · Default fields of this type" in html and "4410-2231" in html
    assert "2 · New fields found" in html and "3 · New document type" not in html
    fields = {f["name"]: f for f in _field_values(html)}
    assert "account_number" not in fields                     # already a default field
    assert {"billing_period", "service_type", "closing_message", "meter_number"} <= set(fields)
    # ranking: supported + high prevalence first; unsupported evidence goes last
    order = re.findall(r"<code>([a-z_]+)</code> (?:<span|<div)", html.split("2 · New fields")[1])
    assert order.index("billing_period") < order.index("service_type") < \
        order.index("closing_message") < order.index("meter_number")
    assert "evidence not found in document" in html
    assert "seen in 1 of 1 trained" in html
    sample = (await db.scalars(select(TrainingSample))).one()
    assert sample.category == "utility_bill" and "billing_period" in sample.fields
    assert "meter_number" not in sample.fields                  # unsupported fields not counted
    # pre-selection: common + supported only
    checked = re.findall(r"value='([^']+)' checked", html)
    names = [json.loads(v.replace("&#34;", '"'))["name"] for v in checked]
    assert "billing_period" in names and "service_type" in names
    assert "closing_message" not in names and "meter_number" not in names


async def test_add_selected_fields_creates_new_version(admin_client, client, state, db):
    fake, pid, token = await _setup(admin_client, client, state)
    html = (await _train(client, token, pid)).text
    sid = re.search(r'action="/admin/types/(sch_[a-z0-9]+)/add-fields"', html).group(1)
    pick = [f for f in _field_values(html) if f["name"] in ("billing_period", "service_type")]
    r = await client.post(f"/admin/types/{sid}/add-fields",
                          data={"csrf_token": token, "field": [json.dumps(f) for f in pick]})
    assert r.status_code == 303, r.text[:300]
    page = await client.get(r.headers["location"])
    assert "v2" in page.text and "billing_period" in page.text and "Training" in page.text
    rows = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "utility_bill"))).all()
    by_v = {r.version: r for r in rows}
    assert by_v[1].status == "inactive" and by_v[2].status == "approved"
    assert [f["name"] for f in by_v[2].fields][-2:] == ["billing_period", "service_type"]
    # next training run: the added fields are default fields now and are not offered again
    html2 = (await _train(client, token, pid)).text
    offered = {f["name"] for f in _field_values(html2)}
    assert "billing_period" not in offered
    assert "billing_period" in fake.requests[-1]["messages"][0]["content"]  # in known list
    assert "seen in 2 of 2 trained" in html2
    # nothing selected / duplicates / bad CSRF are rejected
    r = await client.post(f"/admin/types/{by_v[2].id}/add-fields", data={"csrf_token": token})
    assert r.status_code == 422 and "Select at least one field" in r.text
    r = await client.post(f"/admin/types/{by_v[2].id}/add-fields",
                          data={"csrf_token": token, "field": [json.dumps(pick[0])]})
    assert r.status_code == 422 and "already part" in r.text
    r = await client.post(f"/admin/types/{by_v[2].id}/add-fields",
                          data={"csrf_token": "bad", "field": [json.dumps(pick[0])]})
    assert r.status_code == 403


async def test_custom_fields_can_be_added_to_the_type(admin_client, client, state):
    fake, pid, token = await _setup(admin_client, client, state)
    html = (await _train(client, token, pid, extract_fields="due date")).text
    custom = [f for f in _field_values(html) if f["name"] == "due_date"]
    # "due date" maps to the existing due_date default field, so it is not offered again
    assert custom == []
    fake.values = {**fake.values, "late fee": ("5.00 CAD", "Amount due: 125.50 CAD", 0.6)}
    html = (await _train(client, token, pid, extract_fields="late fee")).text
    late = [f for f in _field_values(html) if f["name"] == "late_fee"]
    assert late and late[0]["type"] == "currency" and "your field" in html


async def test_unknown_document_becomes_new_type(admin_client, client, state, db):
    fake = FakeClaude(category="other")
    fake, pid, token = await _setup(admin_client, client, state, fake)
    html = (await _train(client, token, pid)).text
    assert "3 · New document type" in html and "2 · New fields" not in html
    # for a new type the LLM is asked for all fields (no known list)
    assert "Fields already known (do not list these): (none)" in \
        fake.requests[-1]["messages"][0]["content"]
    assert 'value="pet_adoption_form"' in html                   # suggested type id
    fields = _field_values(html)
    assert "account_number" in {f["name"] for f in fields}
    r = await client.post("/admin/types/create-from-training", data={
        "csrf_token": token, "category": "electricity_bill", "label": "Electricity bill",
        "description": "Monthly power bill", "from_category": "pet_adoption_form",
        "field": [json.dumps(f) for f in fields if f["name"] in ("account_number",
                                                                  "billing_period")]})
    assert r.status_code == 303, r.text[:300]
    new = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "electricity_bill"))).one()
    assert new.status == "approved" and [f["name"] for f in new.fields] == [
        "account_number", "billing_period"]
    proposal = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "pet_adoption_form"))).one()
    assert proposal.status == "inactive"
    samples = (await db.scalars(select(TrainingSample))).all()
    assert {s.category for s in samples} == {"electricity_bill"}
    # the new type is offered to the classifier next time
    fake.category = "electricity_bill"
    await _train(client, token, pid)
    enum = [b for b in fake.requests if "alternatives" in b["output_config"]["format"][
        "schema"]["properties"]][-1]["output_config"]["format"]["schema"]["properties"][
        "category"]["enum"]
    assert "electricity_bill" in enum
    # a type name that already exists is refused
    r = await client.post("/admin/types/create-from-training", data={
        "csrf_token": token, "category": "utility_bill", "label": "Dup",
        "field": [json.dumps(fields[0])]})
    assert r.status_code == 422 or r.status_code == 409


async def test_field_discovery_failure_keeps_results(admin_client, client, state):
    fake = FakeClaude()
    fake.discovered = "not a list"
    fake, pid, token = await _setup(admin_client, client, state, fake)
    html = (await _train(client, token, pid)).text
    assert "4410-2231" in html and "Field discovery" in html and "LLM_BAD_OUTPUT" in html


async def test_api_uploads_do_not_run_training(admin_client, client, state, db):
    fake = FakeClaude()
    state.llm_transport = fake.transport
    await add_claude(admin_client)
    key = (await create_project(admin_client))["credentials"]["api_key"]
    await client.post("/api/v1/documents/upload", headers={"X-API-Key": key},
                      files={"file": ("b.pdf", pdfs.text_pdf(1), "application/pdf")})
    assert "field_discovery" not in fake.kinds()
    assert (await db.scalars(select(TrainingSample))).first() is None


def test_postprocess_discovered_sanitizes():
    text = "[Page 1]\nRef: AB-1\nTotal: $5\n"
    out = postprocess_discovered([
        {"name": "Ref Number!", "type": "weird", "value": "AB-1", "evidence": "Ref: AB-1",
         "prevalence": 3, "page": 4},
        {"name": "ref_number", "value": "dup", "evidence": "Ref: AB-1", "prevalence": 1},
        {"name": "total", "type": "currency", "value": "$5", "evidence": "Total: $5",
         "prevalence": 0.4},
        {"name": "known_one", "value": "x", "evidence": "x"},
        {"name": "empty", "value": "", "evidence": ""},
        {"name": "9lives", "value": "x", "evidence": "nope", "prevalence": "abc"},
        "junk"], known=["Known One"], text=text)
    names = [f["name"] for f in out]
    assert names == ["ref_number", "total", "f_9lives"]
    assert out[0]["type"] == "string" and out[0]["prevalence"] == 1.0 and out[0]["page"] == 1
    assert out[1]["value"] == 5.0
    assert out[2]["supported"] is False and out[2]["prevalence"] == 0.0
