"""Pydantic models and input normalizers for NoPeek REST and MCP interfaces."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

_CURRENCY_ALIASES = {
    "₹": "INR",
    "RS": "INR",
    "RUPEE": "INR",
    "RUPEES": "INR",
    "$": "USD",
    "US$": "USD",
    "DOLLAR": "USD",
    "DOLLARS": "USD",
    "€": "EUR",
    "EURO": "EUR",
    "£": "GBP",
    "S$": "SGD",
}


def normalize_currency_code(raw: Any) -> str:
    """Normalize currency symbols or common labels into uppercase ISO-style codes."""
    if not isinstance(raw, str):
        return "INR"
    cleaned = raw.strip().upper()
    if not cleaned:
        return "INR"
    if cleaned in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[cleaned]
    if "INR" in cleaned or "₹" in cleaned:
        return "INR"
    if "USD" in cleaned:
        return "USD"
    return cleaned[:10]


class LineItemInput(BaseModel):
    """Single standardized work/supply item that every vendor must price."""

    name: str = Field(..., min_length=1, max_length=200)
    unit: str = Field(default="unit", min_length=1, max_length=50)
    quantity: float = Field(default=1.0, gt=0)
    is_mandatory: bool = Field(default=True)

    @field_validator("name", "unit", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> str:
        text = str(value).strip() if value is not None else ""
        if not text:
            raise ValueError("Line item name and unit must not be empty.")
        return text

    @field_validator("quantity", mode="before")
    @classmethod
    def _coerce_quantity(cls, value: Any) -> float:
        if value is None or value == "":
            return 1.0
        if isinstance(value, str):
            value = value.replace(",", "").strip()
        num = float(value)
        if num <= 0:
            raise ValueError("Quantity must be greater than 0.")
        return num


class CreateRoomRequest(BaseModel):
    """Payload for creating a new sealed-quote room."""

    title: str = Field(..., min_length=2, max_length=200)
    description: str = Field(default="", max_length=2000)
    currency: str = Field(default="INR", min_length=1, max_length=10)
    unlock_at: str | None = Field(default=None)
    unlock_hours_from_now: float = Field(default=48.0, gt=0, le=8760)
    line_items: list[LineItemInput] = Field(..., min_length=1, max_length=50)
    vendor_names: list[str] = Field(
        default_factory=lambda: ["Vendor A", "Vendor B", "Vendor C"],
        min_length=1,
        max_length=20,
    )

    @field_validator("currency", mode="before")
    @classmethod
    def _norm_currency(cls, value: Any) -> str:
        return normalize_currency_code(value)


class UpdateRoomRequest(BaseModel):
    """Editable fields while a room is still in draft state."""

    title: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    currency: str | None = Field(default=None, min_length=1, max_length=10)
    unlock_at: str | None = Field(default=None)
    line_items: list[LineItemInput] | None = Field(default=None, min_length=1, max_length=50)
    vendor_names: list[str] | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("currency", mode="before")
    @classmethod
    def _norm_currency(cls, value: Any) -> str | None:
        if value is None:
            return None
        return normalize_currency_code(value)


class BidLineInput(BaseModel):
    """Vendor price entry for a single line item."""

    line_item_id: str = Field(..., min_length=1)
    unit_price: float = Field(default=0.0, ge=0)
    is_excluded: bool = Field(default=False)


class SubmitBidRequest(BaseModel):
    """Vendor sealed-envelope submission payload."""

    prices: list[BidLineInput] = Field(..., min_length=1)
    notes: str = Field(default="", max_length=1000)


class AwardRoomRequest(BaseModel):
    """Award decision payload after quotes have unlocked."""

    slot_id: str = Field(..., min_length=1)
    award_reason: str = Field(default="", max_length=1000)
