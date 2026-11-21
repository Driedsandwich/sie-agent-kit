"""Provenance for extracted values: where a value came from and how sure we are."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Status = Literal["confirmed", "inferred"]


@dataclass(frozen=True)
class Locator:
    source_id: str                                   # document / message / log id inside a world
    page: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    bbox: tuple[float, float, float, float] | None = None   # x0, y0, x1, y1 in page units


@dataclass(frozen=True)
class Evidence:
    id: str
    field: str                 # e.g. "invoice.total", "promise.due_date"
    value: Any
    locator: Locator
    status: Status             # "confirmed" only when read verbatim from a source
    confidence: float | None
    extracted_by: str          # model id or rule name
