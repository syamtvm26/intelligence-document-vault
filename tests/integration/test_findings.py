import re

from sqlalchemy import select

from app.infrastructure.db.models import ExtractionSchema, TrainingSample
from tests.conftest import create_project, upload
from tests.fakes_llm import FakeClaude
from tests.fixtures import pdfs
from tests.integration.test_training import _setup, _train

FINDING = "There is no policy number, so this is an insurance quote, not a policy."
QUOTE_SCHEMA = {"category": "insurance_quote", "label": "Insurance quote",
                "description": "A price quote for insurance before a policy exists.",
                "fields": [{"name": "quote_number", "type": "string", "description": "",
                            "required": False},
                           {"name": "premium", "type": "currency", "description": "",
                            "required": True}]}


def _doc_id(html):
    return re.search(r'action="/admin/train/(doc_[a-z0-9]+)/revise"', html).group(1)


async def test_findings_revise_and_become_rules(admin_client, client, state, db):
    fake = FakeClaude(category="insurance", discovery=QUOTE_SCHEMA)
    fake.revised_category = "other"
    key = (await create_project(admin_client, "Api Project"))["credentials"]["api_key"]
    fake, pid, token = await _setup(admin_client, client, state, fake)
    html = (await _train(client, token, pid)).text
    assert "Your findings" in html and "kept (encrypted) so you can revise" in html
    doc = _doc_id(html)
    before = len(fake.requests)

    r = await client.post(f"/admin/train/{doc}/revise",
                          data={"csrf_token": token, "feedback": FINDING})
    assert r.status_code == 200, r.text[:300]
    html = r.text
    revised = fake.requests[before:]
    assert [b for b in revised if FINDING in b["system"]], "findings must reach the LLM"
    assert all(FINDING not in b["messages"][0]["content"] for b in revised)  # not in the doc
    assert "Revised with your findings" in html
    m = re.search(r"Type changed:.*", html)
    assert m, re.findall(r"Type unchanged:.*", html)
    assert "<code>insurance</code> → <code>insurance_quote</code>" in m.group(0)
    assert "3 · New document type" in html and 'value="insurance_quote"' in html
    assert "revise_classification" in html.replace(" ", "_").lower() or "Revise classification" in html
    # one training sample per document, even after a revision
    samples = (await db.scalars(select(TrainingSample))).all()
    assert len(samples) == 1 and samples[0].category == "insurance_quote"

    ids = re.findall(r'name="type_id" value="(sch_[a-z0-9]+)"', html)
    assert len(ids) == 2                                   # new proposal + previous type
    r = await client.post(f"/admin/train/{doc}/save-rule",
                          data={"csrf_token": token, "rule": FINDING, "type_id": ids})
    assert r.status_code == 303
    rows = {r.category: r for r in (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category.in_(["insurance", "insurance_quote"])))).all()}
    assert rows["insurance"].rules == [FINDING]
    assert rows["insurance_quote"].rules == [FINDING]
    page = await client.get(f"/admin/types/{rows['insurance'].id}")
    assert FINDING in page.text and "Rules from your findings" in page.text

    # the rule now guides every classification, including API uploads
    fake.revised_category = None
    n = len(fake.requests)
    await upload(client, key, pdfs.text_pdf(1))
    cls_req = fake.requests[n]
    assert FINDING in cls_req["system"] and "About 'insurance'" in cls_req["system"]

    # saving the proposal as a real type keeps its rule; new versions keep rules too
    await client.post("/admin/types/create-from-training", data={
        "csrf_token": token, "category": "insurance_quote", "label": "Insurance quote",
        "from_category": "insurance_quote",
        "field": ['{"name": "premium", "type": "currency", "description": ""}']})
    approved = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "insurance_quote",
        ExtractionSchema.status == "approved"))).one()
    assert approved.rules == [FINDING]


async def test_rule_management_on_type_page(admin_client, client, state, db):
    fake, pid, token = await _setup(admin_client, client, state)
    await client.get("/admin/types")                       # seeds the built-in types
    row = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "invoice"))).one()
    r = await client.post(f"/admin/types/{row.id}/rules",
                          data={"csrf_token": token, "rule": "Pro forma invoices are quotes"})
    assert r.status_code == 303
    r = await client.post(f"/admin/types/{row.id}/rules", data={"csrf_token": token, "rule": "x"})
    assert r.status_code == 422
    await db.refresh(row)
    assert row.rules == ["Pro forma invoices are quotes"]
    api = (await admin_client.get(f"/api/v1/admin/schemas/{row.id}")).json()["data"]
    assert api["rules"] == ["Pro forma invoices are quotes"]
    r = await client.post(f"/admin/types/{row.id}/rules/0/delete", data={"csrf_token": token})
    assert r.status_code == 303
    await db.refresh(row)
    assert row.rules == []
    r = await client.post(f"/admin/types/{row.id}/rules/5/delete", data={"csrf_token": token})
    assert r.status_code == 404


async def test_extraction_gets_type_rules(admin_client, client, state, db):
    fake, pid, token = await _setup(admin_client, client, state)
    await client.get("/admin/types")
    row = (await db.scalars(select(ExtractionSchema).where(
        ExtractionSchema.category == "utility_bill"))).one()
    await client.post(f"/admin/types/{row.id}/rules",
                      data={"csrf_token": token, "rule": "Amount due excludes the late fee"})
    await _train(client, token, pid)
    ext_req = [b for b in fake.requests if "status" in str(
        b["output_config"]["format"]["schema"])][0]
    assert "Rules for Utility bill" in ext_req["system"]
    assert "Amount due excludes the late fee" in ext_req["system"]


async def test_revise_guards(admin_client, client, state):
    key = (await create_project(admin_client, "Api Project"))["credentials"]["api_key"]
    fake, pid, token = await _setup(admin_client, client, state)
    html = (await _train(client, token, pid)).text
    doc = _doc_id(html)
    r = await client.post(f"/admin/train/{doc}/revise", data={"csrf_token": token,
                                                              "feedback": "no"})
    assert r.status_code == 422
    r = await client.post(f"/admin/train/{doc}/revise", data={"csrf_token": "bad",
                                                              "feedback": FINDING})
    assert r.status_code == 403
    r = await client.post(f"/admin/train/{doc}/save-rule", data={"csrf_token": token,
                                                                 "rule": FINDING})
    assert r.status_code == 422                            # no type chosen
    # API documents (not training runs) cannot be revised from the training page
    api_doc = (await upload(client, key, pdfs.text_pdf(1))).json()["data"]["document_id"]
    r = await client.post(f"/admin/train/{api_doc}/revise", data={"csrf_token": token,
                                                                  "feedback": FINDING})
    assert r.status_code == 404
