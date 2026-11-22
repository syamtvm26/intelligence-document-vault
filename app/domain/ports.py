"""Provider interfaces (ports). Infrastructure adapters implement these.

Only the parts needed by Phase 1 are implemented; the rest are declared so later phases
plug in without changing the application layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderHealth:
    ok: bool
    latency_ms: int
    detail: str
    models: list[str] | None = None


class LLMProvider(Protocol):
    async def health_check(self) -> ProviderHealth: ...

    async def complete_json(self, *, system: str, user: str, json_schema: dict[str, Any],
                            timeout: float, schema_name: str = "result") -> Any: ...
    # returns adapters.JSONCompletion (data dict + token usage)


class EmbeddingProvider(Protocol):           # Phase 5
    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class OCRProvider(Protocol):                 # Phase 2
    async def ocr_page(self, image_png: bytes) -> tuple[str, float]: ...


class ObjectStorage(Protocol):               # Phase 2/4
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


class VectorStore(Protocol):                 # Phase 5
    async def upsert(self, points: list[dict[str, Any]]) -> None: ...
    async def search(self, vector: list[float], filters: dict[str, Any],
                     limit: int) -> list[dict[str, Any]]: ...
    async def delete_by_document(self, project_id: str, document_id: str) -> None: ...
