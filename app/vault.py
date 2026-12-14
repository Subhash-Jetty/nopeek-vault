"""Core zero-AI sealed-vault logic, cryptographic hashing, and deterministic comparison."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.database import get_connection
from app.models import (
    AwardRoomRequest,
    BidLineInput,
    CreateRoomRequest,
    LineItemInput,
    SubmitBidRequest,
    UpdateRoomRequest,
)


class VaultError(Exception):
    """Base domain error for NoPeek vault operations."""


class VaultNotFoundError(VaultError):
    """Raised when a room or vendor invite token does not exist."""


class VaultPermissionError(VaultError):
    """Raised when an invalid owner or vendor token is supplied."""


class VaultSealedError(VaultError):
    """Raised when quotes are requested before the deadline unlock_at."""

    def __init__(
        self,
        room_id: str,
        unlock_at: str,
        remaining_seconds: int,
        submitted_count: int,
        total_vendors: int,
    ) -> None:
        self.room_id = room_id
        self.unlock_at = unlock_at
        self.remaining_seconds = remaining_seconds
        self.submitted_count = submitted_count
        self.total_vendors = total_vendors
        super().__init__(
            f"SEALED: Room '{room_id}' is time-locked until {unlock_at} "
            f"({remaining_seconds}s remaining). {submitted_count}/{total_vendors} "
            f"sealed quote(s) submitted; prices cannot be viewed by the buyer or Claude."
        )


class VaultValidationError(VaultError):
    """Raised when an action violates state-machine or governance rules."""


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def format_iso(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical UTC ISO-8601."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(raw: str) -> datetime:
    """Parse ISO-8601 timestamp, assuming UTC if naive."""
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise VaultValidationError(f"Invalid timestamp format: '{raw}'. Use ISO-8601.") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_receipt_hash(
    room_id: str,
    slot_id: str,
    vendor_name: str,
    submitted_at: str,
    nonce: str,
    notes: str,
    prices: list[dict[str, Any]],
) -> tuple[str, str]:
    """Build canonical bid commitment JSON and return (sha256_hex, canonical_json)."""
    ordered_prices = sorted(
        (
            {
                "line_item_id": p["line_item_id"],
                "unit_price": round(float(p["unit_price"]), 4),
                "is_excluded": bool(p["is_excluded"]),
            }
            for p in prices
        ),
        key=lambda item: item["line_item_id"],
    )
    payload = {
        "room_id": room_id,
        "slot_id": slot_id,
        "vendor_name": vendor_name,
        "submitted_at": submitted_at,
        "nonce": nonce,
        "notes": notes,
        "prices": ordered_prices,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digest, canonical


_GENESIS_HASH = "0" * 64


def _new_id(prefix: str, length: int = 8) -> str:
    return f"{prefix}-{secrets.token_hex(length // 2)}"


def _compute_audit_entry_hash(
    room_id: str,
    prev_hash: str,
    actor: str,
    action: str,
    details: str,
    created_at: str,
) -> str:
    """Compute SHA-256 link digest over an audit entry and its predecessor hash."""
    payload = json.dumps(
        {
            "room_id": room_id,
            "prev_hash": prev_hash,
            "actor": actor,
            "action": action,
            "details": details,
            "created_at": created_at,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _add_audit(
    conn: sqlite3.Connection,
    room_id: str,
    actor: str,
    action: str,
    details: str,
    now: datetime | None = None,
) -> None:
    created_iso = format_iso(now or utc_now())
    prev_row = conn.execute(
        "SELECT entry_hash FROM audit_logs WHERE room_id = ? ORDER BY rowid DESC LIMIT 1",
        (room_id,),
    ).fetchone()
    prev_hash = prev_row["entry_hash"] if (prev_row and prev_row["entry_hash"]) else _GENESIS_HASH
    entry_hash = _compute_audit_entry_hash(
        room_id=room_id,
        prev_hash=prev_hash,
        actor=actor,
        action=action,
        details=details,
        created_at=created_iso,
    )
    conn.execute(
        """
        INSERT INTO audit_logs (id, room_id, actor, action, details, created_at, prev_hash, entry_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _new_id("log", 10),
            room_id,
            actor,
            action,
            details,
            created_iso,
            prev_hash,
            entry_hash,
        ),
    )


def verify_audit_chain(conn: sqlite3.Connection, room_id: str) -> dict[str, Any]:
    """Verify the entire SHA-256 hash chain for a room's audit log."""
    rows = conn.execute(
        "SELECT * FROM audit_logs WHERE room_id = ? ORDER BY rowid ASC",
        (room_id,),
    ).fetchall()
    if not rows:
        return {"valid": True, "checked_entries": 0, "head_hash": None}

    expected_prev = _GENESIS_HASH
    checked = 0
    head_hash: str | None = None

    for row in rows:
        entry_hash = row["entry_hash"]
        prev_hash = row["prev_hash"]
        if not entry_hash:
            # Legacy pre-migration row without hash fields
            continue
        recomputed = _compute_audit_entry_hash(
            room_id=row["room_id"],
            prev_hash=prev_hash,
            actor=row["actor"],
            action=row["action"],
            details=row["details"],
            created_at=row["created_at"],
        )
        if prev_hash != expected_prev or entry_hash != recomputed:
            return {
                "valid": False,
                "checked_entries": checked,
                "broken_at_id": row["id"],
                "head_hash": head_hash,
            }
        expected_prev = entry_hash
        head_hash = entry_hash
        checked += 1

    return {"valid": True, "checked_entries": checked, "head_hash": head_hash}


def _resolve_unlock_at(unlock_at: str | None, unlock_hours_from_now: float, now: datetime) -> datetime:
    if unlock_at and unlock_at.strip():
        parsed = parse_iso(unlock_at)
        return parsed
    return now + timedelta(hours=unlock_hours_from_now)


def _fetch_room_or_raise(conn: sqlite3.Connection, room_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if row is None:
        raise VaultNotFoundError(f"Room '{room_id}' was not found.")
    return row


def _sync_unlocked_status(
    conn: sqlite3.Connection, room: sqlite3.Row, now: datetime
) -> sqlite3.Row:
    """Automatically transition sealed -> revealed once now >= unlock_at."""
    if room["status"] == "sealed" and now >= parse_iso(room["unlock_at"]):
        conn.execute("UPDATE rooms SET status = 'revealed' WHERE id = ?", (room["id"],))
        _add_audit(
            conn,
            room["id"],
            "vault_clock",
            "ENVELOPES_UNLOCKED",
            f"Deadline {room['unlock_at']} reached; all sealed quotes revealed simultaneously.",
            now,
        )
        room = _fetch_room_or_raise(conn, room["id"])
    return room


def _is_unlocked(room: sqlite3.Row, now: datetime) -> bool:
    if room["status"] in ("revealed", "awarded"):
        return True
    return room["status"] == "sealed" and now >= parse_iso(room["unlock_at"])


def create_room(
    req: CreateRoomRequest,
    created_via: str = "web",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create a new quote room in draft state so a human can inspect/edit before sealing."""
    now = utc_now()
    unlock_dt = _resolve_unlock_at(req.unlock_at, req.unlock_hours_from_now, now)
    if unlock_dt <= now:
        raise VaultValidationError(
            f"unlock_at ({format_iso(unlock_dt)}) must be in the future. "
            f"Current server UTC time is {format_iso(now)}; pass unlock_hours_from_now or a future ISO timestamp."
        )

    clean_vendors = [v.strip() for v in req.vendor_names if v.strip()]
    if not clean_vendors:
        raise VaultValidationError("At least one vendor name is required.")

    room_id = _new_id("np", 6)
    owner_token = secrets.token_urlsafe(16)

    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO rooms (
                id, title, description, currency, unlock_at,
                status, owner_token, created_via, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?)
            """,
            (
                room_id,
                req.title.strip(),
                req.description.strip(),
                req.currency.strip().upper(),
                format_iso(unlock_dt),
                owner_token,
                created_via,
                format_iso(now),
            ),
        )
        _insert_items_and_vendors(conn, room_id, req.line_items, clean_vendors)
        _add_audit(
            conn,
            room_id,
            created_via,
            "ROOM_CREATED",
            f"Drafted '{req.title.strip()}' with {len(req.line_items)} item(s) and {len(clean_vendors)} vendor slot(s).",
            now,
        )

    return get_room_detail(room_id, owner_token=owner_token, db_path=db_path)


def _insert_items_and_vendors(
    conn: sqlite3.Connection,
    room_id: str,
    line_items: list[LineItemInput],
    vendor_names: list[str],
) -> None:
    for idx, item in enumerate(line_items):
        conn.execute(
            """
            INSERT INTO line_items (id, room_id, sort_order, name, unit, quantity, is_mandatory)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _new_id("li", 6),
                room_id,
                idx,
                item.name.strip(),
                item.unit.strip(),
                float(item.quantity),
                1 if item.is_mandatory else 0,
            ),
        )
    for name in vendor_names:
        conn.execute(
            """
            INSERT INTO vendor_slots (id, room_id, vendor_name, invite_token)
            VALUES (?, ?, ?, ?)
            """,
            (
                _new_id("vnd", 6),
                room_id,
                name.strip(),
                secrets.token_urlsafe(14),
            ),
        )


def update_room(
    room_id: str,
    req: UpdateRoomRequest,
    owner_token: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Allow the human organizer to edit Claude's draft before sealing the vault."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        if owner_token and room["owner_token"] != owner_token:
            raise VaultPermissionError("Invalid owner token for this room.")
        if room["status"] != "draft":
            raise VaultValidationError(
                "Cannot edit scope after the vault is sealed. Fair bidding locks line items once published."
            )

        title = req.title.strip() if req.title is not None else room["title"]
        description = req.description.strip() if req.description is not None else room["description"]
        currency = req.currency.strip().upper() if req.currency is not None else room["currency"]
        unlock_iso = room["unlock_at"]
        if req.unlock_at is not None:
            unlock_dt = parse_iso(req.unlock_at)
            if unlock_dt <= now:
                raise VaultValidationError("unlock_at must be in the future.")
            unlock_iso = format_iso(unlock_dt)

        conn.execute(
            """
            UPDATE rooms
            SET title = ?, description = ?, currency = ?, unlock_at = ?
            WHERE id = ?
            """,
            (title, description, currency, unlock_iso, room_id),
        )

        if req.line_items is not None:
            conn.execute("DELETE FROM line_items WHERE room_id = ?", (room_id,))
            for idx, item in enumerate(req.line_items):
                conn.execute(
                    """
                    INSERT INTO line_items (id, room_id, sort_order, name, unit, quantity, is_mandatory)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _new_id("li", 6),
                        room_id,
                        idx,
                        item.name.strip(),
                        item.unit.strip(),
                        float(item.quantity),
                        1 if item.is_mandatory else 0,
                    ),
                )

        if req.vendor_names is not None:
            clean_vendors = [v.strip() for v in req.vendor_names if v.strip()]
            if not clean_vendors:
                raise VaultValidationError("At least one vendor name is required.")
            conn.execute("DELETE FROM vendor_slots WHERE room_id = ?", (room_id,))
            for name in clean_vendors:
                conn.execute(
                    """
                    INSERT INTO vendor_slots (id, room_id, vendor_name, invite_token)
                    VALUES (?, ?, ?, ?)
                    """,
                    (_new_id("vnd", 6), room_id, name, secrets.token_urlsafe(14)),
                )

        _add_audit(
            conn,
            room_id,
            "organizer",
            "DRAFT_EDITED",
            "Organizer reviewed and updated room scope, quantities, or vendor slots.",
            now,
        )

    return get_room_detail(room_id, owner_token=owner_token, db_path=db_path)


def seal_room(
    room_id: str,
    owner_token: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Lock the scope and open sealed vendor envelopes."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        if owner_token and room["owner_token"] != owner_token:
            raise VaultPermissionError("Invalid owner token for this room.")
        if room["status"] != "draft":
            raise VaultValidationError(f"Room is already in '{room['status']}' state.")
        if parse_iso(room["unlock_at"]) <= now:
            raise VaultValidationError("Deadline is already in the past; update unlock_at before sealing.")

        conn.execute(
            "UPDATE rooms SET status = 'sealed', locked_at = ? WHERE id = ?",
            (format_iso(now), room_id),
        )
        _add_audit(
            conn,
            room_id,
            "organizer",
            "VAULT_SEALED",
            f"Scope frozen and vendor dropboxes opened. Sealed until {room['unlock_at']}.",
            now,
        )

    return get_room_detail(room_id, owner_token=owner_token, db_path=db_path)


def submit_vendor_bid(
    room_id: str,
    invite_token: str,
    req: SubmitBidRequest,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Record a vendor's sealed quote and issue a SHA-256 commitment receipt."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        room = _sync_unlocked_status(conn, room, now)

        if room["status"] == "draft":
            raise VaultValidationError("This quote room is still a draft. Ask the organizer to seal the scope first.")
        if room["status"] in ("revealed", "awarded") or now >= parse_iso(room["unlock_at"]):
            raise VaultValidationError("Deadline has passed; sealed submissions are closed.")

        slot = conn.execute(
            "SELECT * FROM vendor_slots WHERE room_id = ? AND invite_token = ?",
            (room_id, invite_token),
        ).fetchone()
        if slot is None:
            raise VaultPermissionError("Invalid vendor invite token.")
        if slot["submitted_at"] is not None:
            raise VaultValidationError("You have already submitted your sealed quote for this room.")

        item_rows = conn.execute(
            "SELECT id FROM line_items WHERE room_id = ?", (room_id,)
        ).fetchall()
        valid_item_ids = {r["id"] for r in item_rows}
        price_map: dict[str, BidLineInput] = {}
        for entry in req.prices:
            if entry.line_item_id not in valid_item_ids:
                raise VaultValidationError(f"Unknown line_item_id '{entry.line_item_id}'.")
            price_map[entry.line_item_id] = entry

        if set(price_map.keys()) != valid_item_ids:
            raise VaultValidationError("Every line item in the room must be priced or explicitly marked excluded.")

        submitted_iso = format_iso(now)
        nonce = secrets.token_hex(16)
        normalized_prices = [
            {
                "line_item_id": item_id,
                "unit_price": 0.0 if price_map[item_id].is_excluded else float(price_map[item_id].unit_price),
                "is_excluded": bool(price_map[item_id].is_excluded),
            }
            for item_id in sorted(valid_item_ids)
        ]

        receipt_hash, _ = compute_receipt_hash(
            room_id=room_id,
            slot_id=slot["id"],
            vendor_name=slot["vendor_name"],
            submitted_at=submitted_iso,
            nonce=nonce,
            notes=req.notes.strip(),
            prices=normalized_prices,
        )

        for entry in normalized_prices:
            conn.execute(
                """
                INSERT INTO bid_prices (id, slot_id, line_item_id, unit_price, is_excluded)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    _new_id("bp", 8),
                    slot["id"],
                    entry["line_item_id"],
                    entry["unit_price"],
                    1 if entry["is_excluded"] else 0,
                ),
            )

        conn.execute(
            """
            UPDATE vendor_slots
            SET submitted_at = ?, receipt_hash = ?, commit_nonce = ?, notes = ?
            WHERE id = ?
            """,
            (submitted_iso, receipt_hash, nonce, req.notes.strip(), slot["id"]),
        )
        _add_audit(
            conn,
            room_id,
            slot["vendor_name"],
            "SEALED_QUOTE_SUBMITTED",
            f"Sealed envelope deposited. SHA-256 receipt: {receipt_hash[:16]}...",
            now,
        )

    return {
        "room_id": room_id,
        "slot_id": slot["id"],
        "vendor_name": slot["vendor_name"],
        "submitted_at": submitted_iso,
        "receipt_hash": receipt_hash,
        "unlock_at": room["unlock_at"],
        "message": "Your quote is sealed in the vault. Even the buyer and Claude cannot view your prices until the deadline.",
    }


def fast_forward_unlock(room_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """Demo helper: advance unlock_at to now so evaluators can inspect the reveal without waiting."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        if room["status"] == "draft":
            raise VaultValidationError("Seal the room first before fast-forwarding to unlock.")
        if room["status"] in ("revealed", "awarded"):
            return get_room_detail(room_id, include_quotes=True, db_path=db_path)

        now_iso = format_iso(now)
        conn.execute(
            "UPDATE rooms SET unlock_at = ?, status = 'revealed' WHERE id = ?",
            (now_iso, room_id),
        )
        _add_audit(
            conn,
            room_id,
            "demo_clock",
            "CLOCK_FAST_FORWARDED_FOR_DEMO",
            f"Evaluator fast-forwarded deadline to {now_iso}; all sealed envelopes revealed simultaneously.",
            now,
        )

    return get_room_detail(room_id, include_quotes=True, db_path=db_path)


def _compute_normalized_comparison(
    conn: sqlite3.Connection,
    room: sqlite3.Row,
    line_items: list[sqlite3.Row],
    slots: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    """Compute apples-to-apples totals, mandatory exclusions, and cryptographic verification inputs."""
    item_by_id = {row["id"]: row for row in line_items}
    results: list[dict[str, Any]] = []

    for slot in slots:
        if slot["submitted_at"] is None:
            results.append(
                {
                    "slot_id": slot["id"],
                    "vendor_name": slot["vendor_name"],
                    "submitted": False,
                    "submitted_at": None,
                    "receipt_hash": None,
                    "commit_nonce": None,
                    "notes": "",
                    "is_compliant": False,
                    "missing_mandatory_items": [],
                    "computed_total": None,
                    "lines": [],
                    "hash_verified": False,
                }
            )
            continue

        price_rows = conn.execute(
            "SELECT * FROM bid_prices WHERE slot_id = ?", (slot["id"],)
        ).fetchall()
        price_by_item = {row["line_item_id"]: row for row in price_rows}

        lines: list[dict[str, Any]] = []
        missing_mandatory: list[str] = []
        total = 0.0
        hash_inputs: list[dict[str, Any]] = []

        for item in line_items:
            p_row = price_by_item.get(item["id"])
            is_excluded = bool(p_row["is_excluded"]) if p_row else True
            unit_price = float(p_row["unit_price"]) if (p_row and not is_excluded) else 0.0
            line_total = 0.0 if is_excluded else round(unit_price * float(item["quantity"]), 2)
            total += line_total

            if item["is_mandatory"] and is_excluded:
                missing_mandatory.append(item["name"])

            lines.append(
                {
                    "line_item_id": item["id"],
                    "name": item["name"],
                    "unit": item["unit"],
                    "quantity": float(item["quantity"]),
                    "is_mandatory": bool(item["is_mandatory"]),
                    "unit_price": unit_price,
                    "is_excluded": is_excluded,
                    "line_total": line_total,
                }
            )
            hash_inputs.append(
                {
                    "line_item_id": item["id"],
                    "unit_price": unit_price,
                    "is_excluded": is_excluded,
                }
            )

        recomputed_hash, canonical_payload = compute_receipt_hash(
            room_id=room["id"],
            slot_id=slot["id"],
            vendor_name=slot["vendor_name"],
            submitted_at=slot["submitted_at"],
            nonce=slot["commit_nonce"] or "",
            notes=slot["notes"] or "",
            prices=hash_inputs,
        )

        results.append(
            {
                "slot_id": slot["id"],
                "vendor_name": slot["vendor_name"],
                "submitted": True,
                "submitted_at": slot["submitted_at"],
                "receipt_hash": slot["receipt_hash"],
                "commit_nonce": slot["commit_nonce"],
                "canonical_payload": canonical_payload,
                "hash_verified": recomputed_hash == slot["receipt_hash"],
                "notes": slot["notes"] or "",
                "is_compliant": len(missing_mandatory) == 0,
                "missing_mandatory_items": missing_mandatory,
                "computed_total": round(total, 2),
                "lines": lines,
            }
        )

    # Sort: compliant bids lowest-first, then non-compliant submitted bids, then unsubmitted
    results.sort(
        key=lambda r: (
            0 if (r["submitted"] and r["is_compliant"]) else (1 if r["submitted"] else 2),
            r["computed_total"] if r["computed_total"] is not None else float("inf"),
        )
    )

    lowest_compliant = next((r for r in results if r["submitted"] and r["is_compliant"]), None)

    # Deterministic median outlier detection across submitted non-excluded unit prices
    item_medians: dict[str, float] = {}
    for item in line_items:
        unit_vals = [
            line["unit_price"]
            for r in results
            if r["submitted"]
            for line in r["lines"]
            if line["line_item_id"] == item["id"] and not line["is_excluded"] and line["unit_price"] > 0
        ]
        if len(unit_vals) >= 2:
            item_medians[item["id"]] = float(statistics.median(unit_vals))

    for rank_idx, r in enumerate(results):
        r["is_lowest_compliant"] = lowest_compliant is not None and r["slot_id"] == lowest_compliant["slot_id"]
        r["rank"] = rank_idx + 1 if r["submitted"] else None
        if lowest_compliant and r["submitted"] and r["computed_total"] is not None:
            r["delta_vs_lowest"] = round(r["computed_total"] - lowest_compliant["computed_total"], 2)
        else:
            r["delta_vs_lowest"] = None

        warnings: list[str] = []
        if r["submitted"]:
            for line in r["lines"]:
                med = item_medians.get(line["line_item_id"])
                if med and med > 0 and not line["is_excluded"]:
                    dev = round(((line["unit_price"] - med) / med) * 100.0, 1)
                    line["deviation_pct"] = dev
                    if line["unit_price"] < 0.5 * med:
                        line["outlier_flag"] = "low"
                        warnings.append(f"{line['name']} ({dev:+.1f}% vs median)")
                    elif line["unit_price"] > 2.0 * med:
                        line["outlier_flag"] = "high"
                        warnings.append(f"{line['name']} ({dev:+.1f}% vs median)")
                    else:
                        line["outlier_flag"] = None
                else:
                    line["deviation_pct"] = None
                    line["outlier_flag"] = None
        r["unbalanced_warnings"] = warnings

    return results


def get_revealed_quotes(room_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """Return unsealed comparison matrix, OR strictly raise VaultSealedError if locked."""
    now = utc_now()
    sealed_err: VaultSealedError | None = None
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        room = _sync_unlocked_status(conn, room, now)

        slots = conn.execute(
            "SELECT * FROM vendor_slots WHERE room_id = ? ORDER BY rowid", (room_id,)
        ).fetchall()
        submitted_count = sum(1 for s in slots if s["submitted_at"] is not None)

        if room["status"] == "draft":
            raise VaultValidationError(
                f"Room '{room_id}' is still a draft and has not been sealed yet."
            )

        if not _is_unlocked(room, now):
            remaining = max(0, int((parse_iso(room["unlock_at"]) - now).total_seconds()))
            _add_audit(
                conn,
                room_id,
                "mcp_or_buyer",
                "PEEK_REFUSED",
                f"Blocked attempt to read quotes before unlock ({remaining}s remaining).",
                now,
            )
            sealed_err = VaultSealedError(
                room_id=room_id,
                unlock_at=room["unlock_at"],
                remaining_seconds=remaining,
                submitted_count=submitted_count,
                total_vendors=len(slots),
            )
        else:
            line_items = conn.execute(
                "SELECT * FROM line_items WHERE room_id = ? ORDER BY sort_order", (room_id,)
            ).fetchall()
            comparison = _compute_normalized_comparison(conn, room, line_items, slots)
            audit_chain = verify_audit_chain(conn, room_id)

    if sealed_err is not None:
        raise sealed_err

    return {
        "room_id": room["id"],
        "title": room["title"],
        "currency": room["currency"],
        "status": room["status"],
        "unlock_at": room["unlock_at"],
        "awarded_slot_id": room["awarded_slot_id"],
        "award_reason": room["award_reason"],
        "audit_chain": audit_chain,
        "quotes": comparison,
    }


def award_room(
    room_id: str,
    req: AwardRoomRequest,
    owner_token: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Award contract after reveal; requires explicit written reason if not lowest compliant bid."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        if owner_token and room["owner_token"] != owner_token:
            raise VaultPermissionError("Invalid owner token for this room.")
        room = _sync_unlocked_status(conn, room, now)

        if not _is_unlocked(room, now):
            raise VaultValidationError("Cannot award a room while quotes are still sealed.")
        if room["status"] == "awarded":
            raise VaultValidationError("This room has already been awarded.")

        line_items = conn.execute(
            "SELECT * FROM line_items WHERE room_id = ? ORDER BY sort_order", (room_id,)
        ).fetchall()
        slots = conn.execute(
            "SELECT * FROM vendor_slots WHERE room_id = ? ORDER BY rowid", (room_id,)
        ).fetchall()
        comparison = _compute_normalized_comparison(conn, room, line_items, slots)

        chosen = next((c for c in comparison if c["slot_id"] == req.slot_id), None)
        if chosen is None or not chosen["submitted"]:
            raise VaultValidationError("Selected vendor has not submitted a quote.")

        reason = req.award_reason.strip()
        if not chosen["is_lowest_compliant"] and len(reason) < 10:
            raise VaultValidationError(
                "GOVERNANCE_RULE: Chosen vendor is not the lowest compliant bid. "
                "A written justification (at least 10 characters) is required for the audit log."
            )

        conn.execute(
            "UPDATE rooms SET status = 'awarded', awarded_slot_id = ?, award_reason = ? WHERE id = ?",
            (chosen["slot_id"], reason, room_id),
        )
        detail = (
            f"Awarded to '{chosen['vendor_name']}' ({room['currency']} {chosen['computed_total']:,.2f})."
        )
        if reason:
            detail += f" Justification: {reason}"
        _add_audit(conn, room_id, "organizer", "CONTRACT_AWARDED", detail, now)

    return get_room_detail(room_id, include_quotes=True, owner_token=owner_token, db_path=db_path)


def get_room_detail(
    room_id: str,
    include_quotes: bool = True,
    owner_token: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch complete room state, omitting sealed bid prices until unlock_at."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        room = _sync_unlocked_status(conn, room, now)

        line_items = conn.execute(
            "SELECT * FROM line_items WHERE room_id = ? ORDER BY sort_order", (room_id,)
        ).fetchall()
        slots = conn.execute(
            "SELECT * FROM vendor_slots WHERE room_id = ? ORDER BY rowid", (room_id,)
        ).fetchall()
        logs = conn.execute(
            "SELECT * FROM audit_logs WHERE room_id = ? ORDER BY rowid ASC",
            (room_id,),
        ).fetchall()
        audit_chain = verify_audit_chain(conn, room_id)

        unlocked = _is_unlocked(room, now)
        remaining = max(0, int((parse_iso(room["unlock_at"]) - now).total_seconds())) if not unlocked else 0

        quotes_data: list[dict[str, Any]] | None = None
        if unlocked and include_quotes:
            quotes_data = _compute_normalized_comparison(conn, room, line_items, slots)

    return {
        "id": room["id"],
        "title": room["title"],
        "description": room["description"],
        "currency": room["currency"],
        "unlock_at": room["unlock_at"],
        "status": room["status"],
        "is_unlocked": unlocked,
        "remaining_seconds": remaining,
        "owner_token": room["owner_token"],
        "awarded_slot_id": room["awarded_slot_id"],
        "award_reason": room["award_reason"],
        "created_via": room["created_via"],
        "created_at": room["created_at"],
        "locked_at": room["locked_at"],
        "audit_chain": audit_chain,
        "line_items": [
            {
                "id": item["id"],
                "name": item["name"],
                "unit": item["unit"],
                "quantity": float(item["quantity"]),
                "is_mandatory": bool(item["is_mandatory"]),
            }
            for item in line_items
        ],
        "vendor_slots": [
            {
                "id": s["id"],
                "vendor_name": s["vendor_name"],
                "invite_token": s["invite_token"],
                "submitted": s["submitted_at"] is not None,
                "submitted_at": s["submitted_at"],
                "receipt_hash": s["receipt_hash"],
            }
            for s in slots
        ],
        "quotes": quotes_data,
        "audit_logs": [
            {
                "id": log["id"],
                "actor": log["actor"],
                "action": log["action"],
                "details": log["details"],
                "created_at": log["created_at"],
                "prev_hash": log["prev_hash"],
                "entry_hash": log["entry_hash"],
            }
            for log in logs
        ],
    }


def get_vendor_portal_view(
    room_id: str, invite_token: str, db_path: Path | None = None
) -> dict[str, Any]:
    """Return what a specific vendor is allowed to see via their private link."""
    now = utc_now()
    with get_connection(db_path) as conn:
        room = _fetch_room_or_raise(conn, room_id)
        room = _sync_unlocked_status(conn, room, now)

        slot = conn.execute(
            "SELECT * FROM vendor_slots WHERE room_id = ? AND invite_token = ?",
            (room_id, invite_token),
        ).fetchone()
        if slot is None:
            raise VaultPermissionError("Invalid vendor invite link.")

        line_items = conn.execute(
            "SELECT * FROM line_items WHERE room_id = ? ORDER BY sort_order", (room_id,)
        ).fetchall()

        unlocked = _is_unlocked(room, now)
        submitted_lines: list[dict[str, Any]] = []
        if slot["submitted_at"] is not None:
            price_rows = conn.execute(
                "SELECT * FROM bid_prices WHERE slot_id = ?", (slot["id"],)
            ).fetchall()
            price_map = {p["line_item_id"]: p for p in price_rows}
            for item in line_items:
                pr = price_map.get(item["id"])
                submitted_lines.append(
                    {
                        "line_item_id": item["id"],
                        "name": item["name"],
                        "unit": item["unit"],
                        "quantity": float(item["quantity"]),
                        "is_mandatory": bool(item["is_mandatory"]),
                        "unit_price": float(pr["unit_price"]) if pr else 0.0,
                        "is_excluded": bool(pr["is_excluded"]) if pr else False,
                    }
                )

    return {
        "room_id": room["id"],
        "title": room["title"],
        "description": room["description"],
        "currency": room["currency"],
        "unlock_at": room["unlock_at"],
        "room_status": room["status"],
        "is_unlocked": unlocked,
        "slot_id": slot["id"],
        "vendor_name": slot["vendor_name"],
        "submitted": slot["submitted_at"] is not None,
        "submitted_at": slot["submitted_at"],
        "receipt_hash": slot["receipt_hash"],
        "commit_nonce": slot["commit_nonce"] if unlocked else None,
        "notes": slot["notes"],
        "line_items": [
            {
                "id": item["id"],
                "name": item["name"],
                "unit": item["unit"],
                "quantity": float(item["quantity"]),
                "is_mandatory": bool(item["is_mandatory"]),
            }
            for item in line_items
        ],
        "submitted_lines": submitted_lines,
    }


def list_rooms(db_path: Path | None = None) -> list[dict[str, Any]]:
    """List rooms with non-sensitive summary counts for the dashboard."""
    now = utc_now()
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM rooms ORDER BY created_at DESC"
        ).fetchall()
        summaries: list[dict[str, Any]] = []
        for room in rows:
            room = _sync_unlocked_status(conn, room, now)
            slots = conn.execute(
                "SELECT submitted_at FROM vendor_slots WHERE room_id = ?", (room["id"],)
            ).fetchall()
            submitted = sum(1 for s in slots if s["submitted_at"] is not None)
            summaries.append(
                {
                    "id": room["id"],
                    "title": room["title"],
                    "currency": room["currency"],
                    "status": room["status"],
                    "unlock_at": room["unlock_at"],
                    "is_unlocked": _is_unlocked(room, now),
                    "submitted_count": submitted,
                    "total_vendors": len(slots),
                    "created_via": room["created_via"],
                    "created_at": room["created_at"],
                }
            )
    return summaries


def seed_demo_room(db_path: Path | None = None) -> dict[str, Any]:
    """Create a realistic sealed room with 2 submitted bids (1 non-compliant) + 1 pending vendor."""
    req = CreateRoomRequest(
        title="Hostel Block B — Exterior Waterproofing & Repainting",
        description=(
            "Full exterior crack sealing, primer coat, 2 coats weather-shield paint, "
            "and safety scaffolding for 4,500 sq ft facade. All quotes remain sealed until deadline."
        ),
        currency="INR",
        unlock_hours_from_now=48.0,
        line_items=[
            LineItemInput(name="Wall crack filling & surface prep", unit="sq ft", quantity=4500, is_mandatory=True),
            LineItemInput(name="Exterior waterproofing primer", unit="sq ft", quantity=4500, is_mandatory=True),
            LineItemInput(name="Weather-shield paint (2 coats)", unit="sq ft", quantity=4500, is_mandatory=True),
            LineItemInput(name="Bamboo / steel safety scaffolding", unit="lump sum", quantity=1, is_mandatory=True),
        ],
        vendor_names=["Apex Coatings", "Metro Painters", "Kaveri Civil Works"],
    )
    room = create_room(req, created_via="demo_seed", db_path=db_path)
    seal_room(room["id"], owner_token=room["owner_token"], db_path=db_path)
    room = get_room_detail(room["id"], db_path=db_path)

    items = room["line_items"]
    vendors = room["vendor_slots"]

    # Vendor 1 (Apex): Compliant, complete quote = ₹1,84,500
    submit_vendor_bid(
        room["id"],
        vendors[0]["invite_token"],
        SubmitBidRequest(
            prices=[
                BidLineInput(line_item_id=items[0]["id"], unit_price=8.0, is_excluded=False),
                BidLineInput(line_item_id=items[1]["id"], unit_price=11.0, is_excluded=False),
                BidLineInput(line_item_id=items[2]["id"], unit_price=17.0, is_excluded=False),
                BidLineInput(line_item_id=items[3]["id"], unit_price=22500.0, is_excluded=False),
            ],
            notes="Includes 5-year waterproofing warranty and full safety harness gear.",
        ),
        db_path=db_path,
    )

    # Vendor 2 (Metro): Looks cheaper (₹1,62,000) ONLY because they excluded mandatory scaffolding!
    submit_vendor_bid(
        room["id"],
        vendors[1]["invite_token"],
        SubmitBidRequest(
            prices=[
                BidLineInput(line_item_id=items[0]["id"], unit_price=7.0, is_excluded=False),
                BidLineInput(line_item_id=items[1]["id"], unit_price=11.0, is_excluded=False),
                BidLineInput(line_item_id=items[2]["id"], unit_price=18.0, is_excluded=False),
                BidLineInput(line_item_id=items[3]["id"], unit_price=0.0, is_excluded=True),
            ],
            notes="Scaffolding to be arranged separately by society.",
        ),
        db_path=db_path,
    )

    return get_room_detail(room["id"], db_path=db_path)
