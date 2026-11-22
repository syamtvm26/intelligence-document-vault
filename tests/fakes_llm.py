"""A scripted Anthropic-compatible endpoint for pipeline tests (no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx

UTILITY_VALUES = {
    "provider_name": ("ACME Utilities Inc.", "ACME Utilities Inc. Electricity Bill", 0.95),
    "account_holder": ("Jane Example", "Customer name: Jane Example", 0.97),
    "account_number": ("4410-2231", "Account number: 4410-2231", 0.96),
    "amount_due": ("125.50 CAD", "Amount due: 125.50 CAD", 0.95),
    "due_date": ("November 20, 2026", "Due date: November 20, 2026", 0.94),
    "billing_period_start": ("October 1", "Billing period: October 1 to October 31, 2026", 0.7),
    "billing_period_end": ("October 31, 2026", "Billing period: October 1 to October 31, 2026",
                           0.8),
    # custom-field names used in tests
    "customer email": ("jane@example.com", "Email: jane@example.com", 0.9),  # not in the doc
    "due date": ("November 20, 2026", "Due date: November 20, 2026", 0.94),
}


def _df(name, value, evidence, prevalence, ftype="string"):
    return {"name": name, "label": name.replace("_", " ").title(), "type": ftype,
            "description": f"The {name.replace('_', ' ')}", "value": value,
            "evidence": evidence, "page": 1, "prevalence": prevalence}


DISCOVERED_FIELDS = [
    _df("account_number", "4410-2231", "Account number: 4410-2231", 0.99),   # known: dropped
    _df("billing_period", "October 1 to October 31, 2026",
        "Billing period: October 1 to October 31, 2026", 0.9),
    _df("service_type", "Electricity", "Electricity Bill", 0.8),
    _df("Closing Message", "Thank you for being a valued customer",
        "Thank you for being a valued customer", 0.1, "text"),
    _df("meter_number", "MTR-99", "Meter: MTR-99", 0.7),                     # not in document
]


def kind_of(body: dict[str, Any]) -> str:
    schema = body["output_config"]["format"]["schema"]
    props = schema["properties"]
    if "fields" in props and "prevalence" in props["fields"]["items"]["properties"]:
        return "field_discovery"
    if "alternatives" in props:
        return "classification"
    if "label" in props:
        return "discovery"
    return "extraction"


class FakeClaude:
    def __init__(self, *, category: str = "utility_bill", confidence: float = 0.93,
                 values: dict[str, tuple[str, str, float]] | None = None,
                 discovery: dict[str, Any] | None = None) -> None:
        self.category, self.confidence = category, confidence
        self.values = UTILITY_VALUES if values is None else values
        self.discovery = discovery or {
            "category": "pet_adoption_form", "label": "Pet adoption form",
            "description": "Application to adopt an animal.",
            "fields": [{"name": "applicant_name", "type": "string", "description": "",
                        "required": True},
                       {"name": "pet_name", "type": "string", "description": "",
                        "required": False}]}
        self.discovered = DISCOVERED_FIELDS
        self.revised_category: str | None = None   # used when admin guidance is present
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []
        self.fail_with: int | None = None
        self.malformed_first: set[str] = set()
        self.timeout = False

    def answer(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        if kind == "classification":
            category = self.category
            if self.revised_category and "Guidance from the administrator" in body["system"]:
                category = self.revised_category
            return {"category": category, "subtype": "electricity",
                    "confidence": self.confidence,
                    "alternatives": [{"category": "invoice", "confidence": 0.2}],
                    "language": "en", "reason": "Utility company bill with amount due."}
        if kind == "discovery":
            return self.discovery
        if kind == "field_discovery":
            return {"fields": self.discovered}
        names = body["output_config"]["format"]["schema"]["properties"]["fields"]["items"][
            "properties"]["name"]["enum"]
        fields = []
        for n in names:
            if n in self.values:
                v, ev, c = self.values[n]
                fields.append({"name": n, "status": "found", "value": v, "confidence": c,
                               "page": 1, "evidence": ev})
            else:
                fields.append({"name": n, "status": "not_found", "value": "",
                               "confidence": 0, "page": 0, "evidence": ""})
        return {"fields": fields}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.timeout:
            raise httpx.ReadTimeout("slow", request=request)
        body = json.loads(request.content)
        self.requests.append(body)
        self.headers.append(request.headers)
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"error": {"message": "boom"}})
        kind = kind_of(body)
        if kind in self.malformed_first:
            self.malformed_first.discard(kind)
            text = "Sure! Here is the JSON: {not json"
        else:
            text = json.dumps(self.answer(kind, body))
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 100, "output_tokens": 20}})

    def kinds(self) -> list[str]:
        return [kind_of(b) for b in self.requests]

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


async def add_claude(admin_client, **kw) -> str:
    r = await admin_client.post("/api/v1/admin/llm-providers", json={
        "name": kw.pop("name", "Claude"), "provider_type": "anthropic",
        "model": kw.pop("model", "claude-opus-5-5"), "api_key": "sk-ant-test-0000", **kw})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]
