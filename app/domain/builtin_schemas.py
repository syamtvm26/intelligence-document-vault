"""Built-in extraction schemas, seeded into the schema registry as approved version 1.

Admins can publish new versions from the dashboard; the seed never overwrites them.
Each field is ``(name, type, description, required)``.
"""

from __future__ import annotations

from typing import Any

_F = tuple[str, str, str, bool]

_BUILTINS: dict[str, tuple[str, str, list[_F]]] = {
    "invoice": ("Invoice", "A bill requesting payment for goods or services.", [
        ("vendor_name", "string", "Business issuing the invoice", True),
        ("vendor_address", "address", "Address of the issuer", False),
        ("customer_name", "string", "Person or business being billed", False),
        ("invoice_number", "string", "Invoice identifier", True),
        ("invoice_date", "date", "Date the invoice was issued", True),
        ("due_date", "date", "Payment due date", False),
        ("subtotal", "currency", "Amount before tax", False),
        ("tax_amount", "currency", "Total tax", False),
        ("total_amount", "currency", "Total amount due", True),
        ("currency", "string", "ISO currency code, e.g. CAD", False),
        ("po_number", "string", "Purchase order reference", False),
    ]),
    "utility_bill": ("Utility bill", "Electricity, gas, water, internet or phone bill.", [
        ("provider_name", "string", "Utility company", True),
        ("account_holder", "string", "Name on the account", True),
        ("account_number", "string", "Customer account number", True),
        ("service_address", "address", "Address where service is provided", False),
        ("billing_period_start", "date", "Start of the billing period", False),
        ("billing_period_end", "date", "End of the billing period", False),
        ("statement_date", "date", "Bill or statement date", False),
        ("due_date", "date", "Payment due date", False),
        ("amount_due", "currency", "Total amount due", True),
        ("currency", "string", "ISO currency code", False),
    ]),
    "receipt": ("Receipt", "Proof of a completed purchase.", [
        ("merchant_name", "string", "Store or merchant", True),
        ("merchant_address", "address", "Store address", False),
        ("transaction_date", "date", "Purchase date", True),
        ("subtotal", "currency", "Amount before tax", False),
        ("tax_amount", "currency", "Tax", False),
        ("total_amount", "currency", "Total paid", True),
        ("currency", "string", "ISO currency code", False),
        ("payment_method", "string", "Card, cash, etc.", False),
        ("receipt_number", "string", "Receipt or transaction number", False),
    ]),
    "bank_statement": ("Bank statement", "Periodic statement for a bank account.", [
        ("bank_name", "string", "Financial institution", True),
        ("account_holder", "string", "Account owner", True),
        ("account_number", "string", "Account number (as printed, may be masked)", True),
        ("statement_period_start", "date", "Period start", False),
        ("statement_period_end", "date", "Period end", False),
        ("opening_balance", "currency", "Balance at period start", False),
        ("closing_balance", "currency", "Balance at period end", True),
        ("total_deposits", "currency", "Sum of credits", False),
        ("total_withdrawals", "currency", "Sum of debits", False),
        ("currency", "string", "ISO currency code", False),
    ]),
    "resume": ("Resume", "CV or resume describing a person's experience.", [
        ("full_name", "string", "Candidate name", True),
        ("email", "email", "Email address", False),
        ("phone", "phone", "Phone number", False),
        ("location", "string", "City / region", False),
        ("current_title", "string", "Most recent job title", False),
        ("years_experience", "number", "Total years of experience if stated", False),
        ("skills", "list", "Key skills", False),
        ("education", "list", "Degrees or certifications", False),
        ("employers", "list", "Previous employers", False),
    ]),
    "tax_document": ("Tax document", "Tax slip, return or notice of assessment.", [
        ("form_type", "string", "Form name, e.g. T4, W-2, Notice of Assessment", True),
        ("tax_year", "string", "Tax year", True),
        ("taxpayer_name", "string", "Taxpayer name", True),
        ("taxpayer_id", "string", "SIN/SSN/TIN as printed (may be masked)", False),
        ("issuer_name", "string", "Employer or agency issuing the form", False),
        ("total_income", "currency", "Total or employment income", False),
        ("tax_withheld", "currency", "Income tax deducted", False),
        ("amount_owing_or_refund", "currency", "Balance owing or refund", False),
    ]),
    "employment_letter": ("Employment letter", "Letter confirming employment or an offer.", [
        ("employee_name", "string", "Employee name", True),
        ("employer_name", "string", "Employer", True),
        ("job_title", "string", "Position", False),
        ("start_date", "date", "Employment start date", False),
        ("employment_type", "string", "Full-time, part-time, contract", False),
        ("salary", "currency", "Salary or wage amount", False),
        ("pay_frequency", "string", "Annual, hourly, monthly, etc.", False),
        ("letter_date", "date", "Date of the letter", False),
        ("signatory_name", "string", "Person who signed", False),
    ]),
    "contract": ("Contract", "Agreement between two or more parties.", [
        ("title", "string", "Contract title", False),
        ("parties", "list", "Names of the parties", True),
        ("effective_date", "date", "Effective date", False),
        ("end_date", "date", "Expiry or end date", False),
        ("contract_value", "currency", "Total value if stated", False),
        ("governing_law", "string", "Jurisdiction", False),
        ("termination_notice", "string", "Notice period for termination", False),
        ("signed", "boolean", "Whether signatures are present", False),
    ]),
    "insurance": ("Insurance document", "Policy, certificate or declarations page.", [
        ("insurer_name", "string", "Insurance company", True),
        ("policy_number", "string", "Policy number", True),
        ("policy_holder", "string", "Insured person or business", True),
        ("coverage_type", "string", "Auto, home, life, liability, etc.", False),
        ("effective_date", "date", "Coverage start", False),
        ("expiry_date", "date", "Coverage end", False),
        ("premium", "currency", "Premium amount", False),
        ("deductible", "currency", "Deductible", False),
    ]),
    "purchase_order": ("Purchase order", "Buyer's order for goods or services.", [
        ("po_number", "string", "PO number", True),
        ("buyer_name", "string", "Ordering organization", True),
        ("supplier_name", "string", "Supplier", True),
        ("order_date", "date", "Order date", False),
        ("delivery_date", "date", "Requested delivery date", False),
        ("total_amount", "currency", "Order total", False),
        ("currency", "string", "ISO currency code", False),
        ("shipping_address", "address", "Ship-to address", False),
    ]),
    "government_id": ("Government ID", "Driver's licence, passport, ID card or permit.", [
        ("id_type", "string", "Document type", True),
        ("full_name", "string", "Holder name", True),
        ("id_number", "string", "Document number", True),
        ("date_of_birth", "date", "Date of birth", False),
        ("issue_date", "date", "Issue date", False),
        ("expiry_date", "date", "Expiry date", False),
        ("issuing_authority", "string", "Issuing country, state or province", False),
        ("address", "address", "Address on the document", False),
    ]),
    "medical": ("Medical document", "Medical note, lab result, prescription or claim.", [
        ("patient_name", "string", "Patient", True),
        ("provider_name", "string", "Clinic, doctor or lab", False),
        ("document_date", "date", "Visit or report date", False),
        ("document_kind", "string", "Note, prescription, lab result, claim, etc.", False),
        ("diagnosis", "text", "Diagnosis or reason, if stated", False),
        ("amount", "currency", "Amount billed or claimed", False),
    ]),
}


def builtin_schemas() -> list[dict[str, Any]]:
    out = []
    for category, (label, description, fields) in _BUILTINS.items():
        out.append({"category": category, "label": label, "description": description,
                    "fields": [{"name": n, "type": t, "description": d, "required": r}
                               for n, t, d, r in fields]})
    return out
