"""Remote Model Context Protocol (MCP) server for NoPeek (zero AI inside)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from app import vault
from app.models import CreateRoomRequest, LineItemInput, UpdateRoomRequest

_ROOM_ID_RE = re.compile(r"(np-[a-f0-9]{4,16})", re.IGNORECASE)


def normalize_room_id(raw: str) -> str:
    """Extract canonical room ID even if the caller passes a full URL or hash fragment."""
    cleaned = (raw or "").strip()
    match = _ROOM_ID_RE.search(cleaned)
    if match:
        return match.group(1).lower()
    return cleaned


def _coerce_line_items(raw: list[LineItemInput] | list[dict[str, Any]] | str) -> list[LineItemInput]:
    """Accept native lists or stringified JSON arrays produced by LLM tool callers."""
    data: Any = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ToolError(f"line_items must be a valid JSON array: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise ToolError("line_items must be a non-empty list of work/supply items.")
    return [item if isinstance(item, LineItemInput) else LineItemInput.model_validate(item) for item in data]


def _coerce_vendor_names(raw: list[str] | str | None) -> list[str]:
    """Accept lists, comma-separated strings, or JSON arrays for vendor names."""
    if raw is None:
        return ["Vendor A", "Vendor B", "Vendor C"]
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    raw = [str(v) for v in parsed]
                else:
                    raw = [stripped]
            except json.JSONDecodeError:
                raw = [part for part in stripped.split(",")]
        else:
            raw = [part for part in stripped.split(",")]
    clean = [str(v).strip() for v in raw if str(v).strip()]
    return clean or ["Vendor A", "Vendor B", "Vendor C"]


def get_public_base_url(ctx: Context | None = None) -> str:
    """Resolve the public HTTPS base URL from env vars or incoming HTTP request headers."""
    explicit = os.getenv("NOPEEK_PUBLIC_URL")
    if explicit:
        return explicit.rstrip("/")

    if ctx is not None and ctx.headers:
        headers = {k.lower(): v for k, v in ctx.headers.items()}
        host = headers.get("x-forwarded-host") or headers.get("host")
        if host:
            proto = headers.get("x-forwarded-proto")
            if not proto:
                is_local = host.startswith(("127.0.0.1", "localhost", "[::1]"))
                proto = "http" if is_local else "https"
            return f"{proto}://{host}".rstrip("/")

    render_url = os.getenv("RENDER_EXTERNAL_URL")
    if render_url:
        return render_url.rstrip("/")
    railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN")
    if railway_domain:
        return f"https://{railway_domain.rstrip('/')}"
    return "http://127.0.0.1:8000"


mcp_server = MCPServer(
    name="NoPeek",
    title="NoPeek Sealed-Quote Vault",
    description=(
        "Time-locked sealed-envelope procurement vault. Claude drafts the scope and line items; "
        "a human edits and seals them in NoPeek; external vendors submit sealed prices that nobody "
        "(including Claude) can read until the deadline."
    ),
    instructions=(
        "Use create_quote_room when a user wants to collect competitive quotes without leaks. "
        "Prefer unlock_hours_from_now (for example 48) unless you have an exact future UTC ISO-8601 timestamp. "
        "Always share edit_url so the user can review, edit quantities/terms, and lock the room in NoPeek. "
        "Use update_draft_room only while the room is still a draft; sealed rooms are immutable. "
        "Use get_room_status to inspect submission counts and line items without revealing any prices. "
        "If the user asks to see quotes before the deadline, call get_quotes and relay the server's 403 refusal clearly."
    ),
)


@mcp_server.tool(
    annotations=ToolAnnotations(
        title="Create Sealed Quote Room",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    )
)
def create_quote_room(
    title: str,
    line_items: list[LineItemInput] | str,
    vendor_names: list[str] | str | None = None,
    currency: str = "INR",
    description: str = "",
    unlock_hours_from_now: float = 48.0,
    unlock_at: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create a new draft sealed-quote room from messy project requirements.

    Args:
        title: Short title of the procurement or quote request.
        line_items: Standardized items every vendor must quote against (name, unit, quantity, is_mandatory).
        vendor_names: List of vendor names to invite (defaults to Vendor A, Vendor B, Vendor C).
        currency: Currency code or symbol such as INR or USD.
        description: Optional scope details or acceptance terms.
        unlock_hours_from_now: Hours until sealed envelopes unlock (preferred; defaults to 48).
        unlock_at: Optional explicit future UTC ISO-8601 timestamp (e.g. 2026-12-15T17:00:00Z).
    """
    try:
        items = _coerce_line_items(line_items)
        vendors = _coerce_vendor_names(vendor_names)
        req = CreateRoomRequest(
            title=title,
            description=description,
            currency=currency,
            unlock_at=unlock_at if (unlock_at and unlock_at.strip()) else None,
            unlock_hours_from_now=unlock_hours_from_now,
            line_items=items,
            vendor_names=vendors,
        )
        room = vault.create_room(req, created_via="claude_mcp")
    except (vault.VaultError, ValueError) as exc:
        raise ToolError(str(exc)) from exc

    base = get_public_base_url(ctx)
    edit_url = f"{base}/#room={room['id']}&owner={room['owner_token']}"
    return {
        "room_id": room["id"],
        "title": room["title"],
        "currency": room["currency"],
        "status": room["status"],
        "unlock_at": room["unlock_at"],
        "line_item_count": len(room["line_items"]),
        "vendor_count": len(room["vendor_slots"]),
        "edit_url": edit_url,
        "next_step": (
            "Open edit_url in your browser to review or edit line items, quantities, and deadline, "
            "then click 'Seal & Open Vendor Links' before sharing links with vendors."
        ),
    }


@mcp_server.tool(
    annotations=ToolAnnotations(
        title="Update Draft Quote Room",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def update_draft_room(
    room_id: str,
    title: str | None = None,
    description: str | None = None,
    currency: str | None = None,
    unlock_at: str | None = None,
    line_items: list[LineItemInput] | str | None = None,
    vendor_names: list[str] | str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Update an existing draft quote room before it is sealed. Refuses once sealed."""
    try:
        clean_id = normalize_room_id(room_id)
        parsed_items = _coerce_line_items(line_items) if line_items is not None else None
        parsed_vendors = _coerce_vendor_names(vendor_names) if vendor_names is not None else None
        req = UpdateRoomRequest(
            title=title,
            description=description,
            currency=currency,
            unlock_at=unlock_at if (unlock_at and unlock_at.strip()) else None,
            line_items=parsed_items,
            vendor_names=parsed_vendors,
        )
        room = vault.update_room(clean_id, req)
    except (vault.VaultError, ValueError) as exc:
        raise ToolError(str(exc)) from exc

    base = get_public_base_url(ctx)
    return {
        "room_id": room["id"],
        "title": room["title"],
        "status": room["status"],
        "unlock_at": room["unlock_at"],
        "line_item_count": len(room["line_items"]),
        "vendor_count": len(room["vendor_slots"]),
        "edit_url": f"{base}/#room={room['id']}&owner={room['owner_token']}",
    }


@mcp_server.tool(
    annotations=ToolAnnotations(
        title="Get Quote Room Status",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def get_room_status(room_id: str, ctx: Context | None = None) -> dict[str, Any]:
    """Check non-sensitive scope and submission progress for a quote room without exposing any prices."""
    try:
        clean_id = normalize_room_id(room_id)
        room = vault.get_room_detail(clean_id, include_quotes=False)
    except vault.VaultError as exc:
        raise ToolError(str(exc)) from exc

    base = get_public_base_url(ctx)
    submitted_count = sum(1 for v in room["vendor_slots"] if v["submitted"])
    return {
        "room_id": room["id"],
        "title": room["title"],
        "currency": room["currency"],
        "status": room["status"],
        "unlock_at": room["unlock_at"],
        "is_unlocked": room["is_unlocked"],
        "remaining_seconds": room["remaining_seconds"],
        "submitted_count": submitted_count,
        "total_vendors": len(room["vendor_slots"]),
        "audit_chain": room["audit_chain"],
        "edit_url": f"{base}/#room={room['id']}&owner={room['owner_token']}",
        "line_items": [
            {
                "name": li["name"],
                "unit": li["unit"],
                "quantity": li["quantity"],
                "is_mandatory": li["is_mandatory"],
            }
            for li in room["line_items"]
        ],
        "vendors": [
            {
                "vendor_name": v["vendor_name"],
                "submitted": v["submitted"],
                "submitted_at": v["submitted_at"],
                "receipt_hash_prefix": v["receipt_hash"][:16] if v["receipt_hash"] else None,
            }
            for v in room["vendor_slots"]
        ],
    }


@mcp_server.tool(
    annotations=ToolAnnotations(
        title="Reveal Sealed Vendor Quotes",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def get_quotes(room_id: str, ctx: Context | None = None) -> dict[str, Any]:
    """Reveal normalized apples-to-apples vendor quotes. REFUSES if the deadline has not passed."""
    clean_id = normalize_room_id(room_id)
    try:
        return vault.get_revealed_quotes(clean_id)
    except vault.VaultSealedError as exc:
        raise ToolError(f"REFUSED (403 SEALED): {exc}") from exc
    except vault.VaultValidationError as exc:
        if "draft" in str(exc).lower():
            try:
                room = vault.get_room_detail(clean_id, include_quotes=False)
                base = get_public_base_url(ctx)
                edit_url = f"{base}/#room={room['id']}&owner={room['owner_token']}"
                raise ToolError(
                    f"{exc} Open {edit_url} to review, edit, and click 'Seal & Open Vendor Links' first."
                ) from exc
            except vault.VaultError:
                pass
        raise ToolError(str(exc)) from exc
    except vault.VaultError as exc:
        raise ToolError(str(exc)) from exc


@mcp_server.tool(
    annotations=ToolAnnotations(
        title="List Quote Rooms",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def list_rooms() -> dict[str, Any]:
    """List existing NoPeek quote rooms with non-sensitive submission counts."""
    rooms = vault.list_rooms()
    return {"rooms": rooms, "count": len(rooms)}


@mcp_server.resource(
    "nopeek://room/{room_id}",
    name="quote_room_manifest",
    title="NoPeek Room Manifest",
    description="Non-sensitive sealed-room scope, submission receipts, and audit chain integrity status.",
    mime_type="application/json",
)
def read_room_manifest(room_id: str) -> str:
    """Expose non-sensitive room state as an MCP Resource without leaking sealed prices."""
    try:
        clean_id = normalize_room_id(room_id)
        room = vault.get_room_detail(clean_id, include_quotes=False)
    except vault.VaultError as exc:
        raise ResourceError(str(exc)) from exc

    manifest = {
        "room_id": room["id"],
        "title": room["title"],
        "description": room["description"],
        "currency": room["currency"],
        "status": room["status"],
        "unlock_at": room["unlock_at"],
        "is_unlocked": room["is_unlocked"],
        "audit_chain": room["audit_chain"],
        "line_items": room["line_items"],
        "vendors": [
            {
                "vendor_name": v["vendor_name"],
                "submitted": v["submitted"],
                "submitted_at": v["submitted_at"],
                "receipt_hash": v["receipt_hash"],
            }
            for v in room["vendor_slots"]
        ],
    }
    return json.dumps(manifest, indent=2)


@mcp_server.prompt(
    name="normalize_rfq_scope",
    title="Draft Sealed Quote Scope",
    description="Turn messy vendor chats, emails, or project specs into a standardized NoPeek quote room.",
)
def normalize_rfq_scope(raw_notes: str, currency: str = "INR", unlock_hours: int = 48) -> str:
    """Guide Claude to decompose raw project requirements into clean standardized line items."""
    return (
        "Convert the messy project notes below into a standardized NoPeek quote room using the "
        "`create_quote_room` tool.\n\n"
        "Rules:\n"
        "1. Break lump-sum descriptions into measurable line items (name, unit, quantity, is_mandatory).\n"
        "2. Explicitly mark hidden cost drivers (scaffolding, primer, taxes, installation, warranty) as mandatory line items so vendors cannot exclude them to look artificially cheap.\n"
        f"3. Use currency '{currency}' and unlock_hours_from_now={unlock_hours} unless a future UTC timestamp is specified.\n"
        "4. After calling `create_quote_room`, give the user the `edit_url` so they can review and seal the scope.\n\n"
        f"Raw notes:\n{raw_notes}"
    )


def build_mcp_starlette_app():
    """Build the stateless Streamable HTTP ASGI sub-app with deterministic JSON responses."""
    return mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False,
        ),
    )
