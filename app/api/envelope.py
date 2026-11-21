from __future__ import annotations

from typing import Any

from app.core.logging import request_id_var


def ok(data: Any) -> dict[str, Any]:
    return {"success": True, "data": data, "request_id": request_id_var.get()}


def error_body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return {"success": False, "error": body, "request_id": request_id_var.get()}
