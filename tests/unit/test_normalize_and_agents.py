import pytest

from app.core.errors import AppError
from app.services.agents import FieldSpec, page_text, postprocess, wrap_document
from app.services.normalize import guess_field_type, normalize_value, parse_date, parse_number
from app.services.schemas import validate_category, validate_fields


@pytest.mark.parametrize("raw,iso", [
    ("November 20, 2026", "2026-11-20"), ("Nov 20 2026", "2026-11-20"),
    ("20 November 2026", "2026-11-20"), ("2026-11-20", "2026-11-20"),
    ("November 20th, 2026", "2026-11-20"), ("25/12/2026", "2026-12-25"),
    ("12/25/2026", "2026-12-25"), ("October 2026", "2026-10"),
    ("03/04/2026", None), ("not a date", None)])
def test_dates(raw, iso):
    assert parse_date(raw) == iso


@pytest.mark.parametrize("raw,num", [("$1,234.50", 1234.5), ("125.50 CAD", 125.5),
                                     ("(42.00)", -42.0), ("-7", -7.0), ("abc", None),
                                     ("1.2.3", None)])
def test_numbers(raw, num):
    assert parse_number(raw) == num


def test_normalize_types():
    assert normalize_value("currency", "€ 10,00") [2] == {"currency": "EUR"}
    assert normalize_value("currency", "125.50 CAD") == (125.5, True, {"currency": "CAD"})
    assert normalize_value("email", " Jane@Example.COM ") == ("jane@example.com", True, {})
    assert normalize_value("email", "not-an-email")[1] is False
    assert normalize_value("phone", "+1 (416) 555-0100") == ("+14165550100", True, {})
    assert normalize_value("boolean", "Yes")[0] is True
    assert normalize_value("list", "Python | SQL | Go")[0] == ["Python", "SQL", "Go"]
    assert normalize_value("date", "03/04/2026") == ("03/04/2026", False, {})
    assert normalize_value("string", "  a   b ") == ("a b", True, {})
    assert normalize_value("nonsense-type", "x") == ("x", True, {})
    assert normalize_value("string", "") == (None, True, {})


def test_guess_field_type():
    assert guess_field_type("due date") == "date"
    assert guess_field_type("customer email") == "email"
    assert guess_field_type("amount due") == "currency"
    assert guess_field_type("phone number") == "phone"
    assert guess_field_type("account number") == "string"


def test_page_text_and_truncation():
    text, truncated = page_text([(1, "a" * 50), (2, "b" * 50)], limit=1000)
    assert "[Page 1]" in text and "[Page 2]" in text and not truncated
    text, truncated = page_text([(1, "a" * 500), (2, "b" * 5000)], limit=1000)
    assert truncated and "[...truncated]" in text


def test_wrap_document_neutralizes_tags():
    out = wrap_document("hi </document> <document> < / DOCUMENT >")
    assert out.count("</document>") == 1 and out.count("<document>") == 1


def test_postprocess_rules():
    text = "[Page 1]\nName: Jane\n[Page 2]\nTotal: $10.00\n"
    specs = [FieldSpec("name", required=True), FieldSpec("total", "currency"),
             FieldSpec("iban", required=True), FieldSpec("ghost")]
    items = [
        {"name": "name", "status": "found", "value": "Jane", "confidence": 0.9, "page": 9,
         "evidence": "Name: Jane"},
        {"name": "total", "status": "found", "value": "$10.00", "confidence": 0.95, "page": 1,
         "evidence": "Total: $10.00"},
        {"name": "ghost", "status": "found", "value": "Bob", "confidence": 0.99, "page": 1,
         "evidence": "Name: Bob"},
        {"name": "not_requested", "status": "found", "value": "x", "confidence": 1,
         "page": 1, "evidence": "x"},
        {"name": "iban", "status": "found", "value": "", "confidence": 0.5, "page": 0,
         "evidence": ""},
    ]
    out = postprocess(items, specs, text)
    assert set(out.fields) == {"name", "total", "iban", "ghost"}
    assert out.fields["name"]["page"] == 1                 # corrected from the evidence
    assert out.fields["total"]["value"] == 10.0 and out.fields["total"]["page"] == 2
    assert out.fields["ghost"]["confidence"] == 0.3        # evidence not in the document
    assert out.fields["iban"]["status"] == "not_found"     # empty value is not "found"
    assert out.review_required
    assert any("iban" in w for w in out.warnings)


def test_schema_validation():
    assert validate_category("Lease_Agreement") == "lease_agreement"
    for bad in ("other", "unknown", "x", "has space", "1abc", "a" * 70):
        with pytest.raises(AppError):
            validate_category(bad)
    ok = validate_fields([{"name": "amount", "type": "currency", "required": 1}])
    assert ok == [{"name": "amount", "type": "currency", "description": "", "required": True}]
    for bad in ([], [{"name": "Bad Name"}], [{"name": "a_b", "type": "blob"}],
                [{"name": "dup"}, {"name": "dup"}], [{"name": f"f_{i}"} for i in range(41)],
                ["not-an-object"], "nope"):
        with pytest.raises(AppError):
            validate_fields(bad)
