"""End-to-end tests for NoPeek sealed vault, governance rules, and Remote MCP."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "test_nopeek.db"
    monkeypatch.setenv("NOPEEK_DB_PATH", str(db_file))
    monkeypatch.setenv("NOPEEK_PUBLIC_URL", "https://nopeek.example.com")
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def test_health_confirms_no_ai_inside(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["ai_inside"] is False


def test_full_sealed_lifecycle_and_governance(client: TestClient) -> None:
    # 1. Create draft room
    create_res = client.post(
        "/api/rooms",
        json={
            "title": "Society Terrace Waterproofing",
            "currency": "INR",
            "unlock_hours_from_now": 24,
            "line_items": [
                {"name": "Crack sealing", "unit": "sq ft", "quantity": 1000, "is_mandatory": True},
                {"name": "Scaffolding", "unit": "lump sum", "quantity": 1, "is_mandatory": True},
            ],
            "vendor_names": ["Alpha Builders", "Beta Coatings", "Gamma Civil"],
        },
    )
    assert create_res.status_code == 201
    room = create_res.json()
    room_id = room["id"]
    owner_token = room["owner_token"]
    assert room["status"] == "draft"

    # 2. Human edits quantities while in draft
    edit_res = client.patch(
        f"/api/rooms/{room_id}?owner_token={owner_token}",
        json={
            "line_items": [
                {"name": "Crack sealing", "unit": "sq ft", "quantity": 1200, "is_mandatory": True},
                {"name": "Scaffolding", "unit": "lump sum", "quantity": 1, "is_mandatory": True},
            ]
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.json()["line_items"][0]["quantity"] == 1200.0

    # 3. Seal the vault; edits must now be rejected
    seal_res = client.post(f"/api/rooms/{room_id}/seal?owner_token={owner_token}")
    assert seal_res.status_code == 200
    sealed_room = seal_res.json()
    assert sealed_room["status"] == "sealed"

    post_seal_edit = client.patch(
        f"/api/rooms/{room_id}?owner_token={owner_token}",
        json={"title": "Tampered Title"},
    )
    assert post_seal_edit.status_code == 400

    items = sealed_room["line_items"]
    vendors = sealed_room["vendor_slots"]

    # 4. Vendor 0 submits complete compliant bid: 1200 * 10 + 1 * 15000 = 27000
    b0 = client.post(
        f"/api/rooms/{room_id}/vendor/{vendors[0]['invite_token']}",
        json={
            "prices": [
                {"line_item_id": items[0]["id"], "unit_price": 10, "is_excluded": False},
                {"line_item_id": items[1]["id"], "unit_price": 15000, "is_excluded": False},
            ],
            "notes": "Full warranty",
        },
    )
    assert b0.status_code == 200
    receipt0 = b0.json()["receipt_hash"]
    assert len(receipt0) == 64

    # 5. Vendor 1 submits lower headline total (1200 * 9 = 10800) by EXCLUDING mandatory scaffolding
    b1 = client.post(
        f"/api/rooms/{room_id}/vendor/{vendors[1]['invite_token']}",
        json={
            "prices": [
                {"line_item_id": items[0]["id"], "unit_price": 9, "is_excluded": False},
                {"line_item_id": items[1]["id"], "unit_price": 0, "is_excluded": True},
            ],
        },
    )
    assert b1.status_code == 200

    # 6. Vendor 2 submits higher compliant bid: 1200 * 12 + 1 * 18000 = 32400
    b2 = client.post(
        f"/api/rooms/{room_id}/vendor/{vendors[2]['invite_token']}",
        json={
            "prices": [
                {"line_item_id": items[0]["id"], "unit_price": 12, "is_excluded": False},
                {"line_item_id": items[1]["id"], "unit_price": 18000, "is_excluded": False},
            ],
        },
    )
    assert b2.status_code == 200

    # 7. Attempt to peek before deadline: MUST BE REFUSED (403) and leak zero prices
    room_view = client.get(f"/api/rooms/{room_id}").json()
    assert room_view["quotes"] is None
    assert room_view["vendor_slots"][0]["receipt_hash"] == receipt0

    peek_res = client.get(f"/api/rooms/{room_id}/quotes")
    assert peek_res.status_code == 403
    assert peek_res.json()["detail"]["code"] == "403_SEALED"

    # 8. Fast-forward deadline to unlock simultaneously
    ff_res = client.post(f"/api/rooms/{room_id}/fast-forward")
    assert ff_res.status_code == 200
    revealed = ff_res.json()
    assert revealed["status"] == "revealed"
    quotes = revealed["quotes"]

    # Ranked #1: Alpha Builders (lowest compliant at 27000)
    assert quotes[0]["vendor_name"] == "Alpha Builders"
    assert quotes[0]["is_compliant"] is True
    assert quotes[0]["is_lowest_compliant"] is True
    assert quotes[0]["computed_total"] == 27000.0
    assert quotes[0]["hash_verified"] is True

    # Ranked #2: Gamma Civil (compliant at 32400)
    assert quotes[1]["vendor_name"] == "Gamma Civil"
    assert quotes[1]["is_compliant"] is True
    assert quotes[1]["delta_vs_lowest"] == 5400.0

    # Ranked #3: Beta Coatings (cheaper headline 10800, flagged non-compliant!)
    assert quotes[2]["vendor_name"] == "Beta Coatings"
    assert quotes[2]["is_compliant"] is False
    assert quotes[2]["missing_mandatory_items"] == ["Scaffolding"]

    # 9. Governance rule: awarding Gamma Civil without written justification must fail
    bad_award = client.post(
        f"/api/rooms/{room_id}/award?owner_token={owner_token}",
        json={"slot_id": quotes[1]["slot_id"], "award_reason": "no"},
    )
    assert bad_award.status_code == 400

    good_award = client.post(
        f"/api/rooms/{room_id}/award?owner_token={owner_token}",
        json={
            "slot_id": quotes[1]["slot_id"],
            "award_reason": "Gamma includes 10-year structural warranty and faster 5-day turnaround.",
        },
    )
    assert good_award.status_code == 200
    awarded = good_award.json()
    assert awarded["status"] == "awarded"
    actions = [a["action"] for a in awarded["audit_logs"]]
    assert "PEEK_REFUSED" in actions
    assert "CONTRACT_AWARDED" in actions
    assert awarded["audit_chain"]["valid"] is True
    assert awarded["audit_chain"]["checked_entries"] == len(awarded["audit_logs"])


def test_audit_chain_detects_tampering_and_median_outliers(
    client: TestClient, tmp_path: Path
) -> None:
    from app.database import get_connection

    room = client.post(
        "/api/rooms",
        json={
            "title": "Unbalanced Bid & Tamper Test",
            "currency": "INR",
            "unlock_hours_from_now": 24,
            "line_items": [
                {"name": "Item A", "unit": "unit", "quantity": 10, "is_mandatory": True},
                {"name": "Item B", "unit": "unit", "quantity": 10, "is_mandatory": True},
            ],
            "vendor_names": ["Normal1", "Normal2", "OutlierBid"],
        },
    ).json()
    rid = room["id"]
    tok = room["owner_token"]
    sealed = client.post(f"/api/rooms/{rid}/seal?owner_token={tok}").json()
    items = sealed["line_items"]
    vendors = sealed["vendor_slots"]

    # Normal1 & Normal2 quote ~100/unit on Item A; OutlierBid quotes 10/unit (-90% vs median!)
    for idx, price_a in enumerate([100, 120, 10]):
        res = client.post(
            f"/api/rooms/{rid}/vendor/{vendors[idx]['invite_token']}",
            json={
                "prices": [
                    {"line_item_id": items[0]["id"], "unit_price": price_a, "is_excluded": False},
                    {"line_item_id": items[1]["id"], "unit_price": 50, "is_excluded": False},
                ]
            },
        )
        assert res.status_code == 200

    unlocked = client.post(f"/api/rooms/{rid}/fast-forward").json()
    assert unlocked["audit_chain"]["valid"] is True
    outlier_quote = next(q for q in unlocked["quotes"] if q["vendor_name"] == "OutlierBid")
    assert outlier_quote["lines"][0]["outlier_flag"] == "low"
    assert len(outlier_quote["unbalanced_warnings"]) == 1

    # Simulate direct DB tampering on an audit log row -> hash chain check MUST fail!
    db_path = tmp_path / "test_nopeek.db"
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE audit_logs SET details = 'Tampered offline' WHERE room_id = ? AND action = 'VAULT_SEALED'",
            (rid,),
        )
    after_tamper = client.get(f"/api/rooms/{rid}").json()
    assert after_tamper["audit_chain"]["valid"] is False
    assert after_tamper["audit_chain"]["broken_at_id"] is not None


def test_mcp_streamable_http_create_and_refuse_peek(client: TestClient) -> None:
    mcp_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    def mcp_call(payload: dict) -> dict:
        res = client.post("/mcp", json=payload, headers=mcp_headers)
        assert res.status_code == 200
        body = res.text
        if "data: " in body:
            # Parse SSE data frame
            for line in body.splitlines():
                if line.startswith("data: "):
                    return json.loads(line[6:])
        return res.json()

    # 1. Initialize handshake
    init_resp = mcp_call(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-claude-sim", "version": "1.0"},
            },
        }
    )
    assert init_resp["result"]["serverInfo"]["name"] == "NoPeek"

    # 2. List tools
    tools_resp = mcp_call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"create_quote_room", "get_room_status", "get_quotes", "list_rooms"} <= tool_names

    # 3. Create quote room via MCP
    create_resp = mcp_call(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "create_quote_room",
                "arguments": {
                    "title": "AC Duct Cleaning",
                    "line_items": [
                        {"name": "Duct sanitization", "unit": "floor", "quantity": 3, "is_mandatory": True}
                    ],
                    "vendor_names": ["CoolAir", "FreshDuct"],
                    "unlock_hours_from_now": 24,
                },
            },
        }
    )
    assert create_resp["result"].get("isError") is not True
    created_payload = json.loads(create_resp["result"]["content"][0]["text"])
    room_id = created_payload["room_id"]
    assert created_payload["edit_url"].startswith("https://nopeek.example.com/#room=")

    # Extract owner token and seal room via web flow
    owner_token = created_payload["edit_url"].split("owner=")[1]
    assert client.post(f"/api/rooms/{room_id}/seal?owner_token={owner_token}").status_code == 200

    # 4. Ask MCP get_quotes before deadline -> MUST BE REFUSED!
    refuse_resp = mcp_call(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_quotes", "arguments": {"room_id": room_id}},
        }
    )
    assert refuse_resp["result"]["isError"] is True
    err_text = refuse_resp["result"]["content"][0]["text"]
    assert "403 SEALED" in err_text

    # 5. Simulate reverse-proxy Host header (Render/Railway) on /mcp and /mcp/
    proxy_headers = {**mcp_headers, "Host": "nopeek-vault.onrender.com"}
    proxy_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_room_status", "arguments": {"room_id": room_id}},
        },
        headers=proxy_headers,
    )
    assert proxy_res.status_code == 200

    trailing_res = client.post(
        "/mcp/",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "list_rooms", "arguments": {}},
        },
        headers=proxy_headers,
    )
    assert trailing_res.status_code == 200

    # 6. Fast-forward unlock -> MCP get_quotes now succeeds
    assert client.post(f"/api/rooms/{room_id}/fast-forward").status_code == 200
    unlock_resp = mcp_call(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "get_quotes", "arguments": {"room_id": room_id}},
        }
    )
    assert unlock_resp["result"].get("isError") is not True
    unlocked_data = json.loads(unlock_resp["result"]["content"][0]["text"])
    assert unlocked_data["room_id"] == room_id
    assert unlocked_data["status"] == "revealed"


def test_official_mcp_clientsession_end_to_end(tmp_path: Path) -> None:
    """Verify real mcp.ClientSession over live TCP Streamable HTTP including dynamic Host resolution."""
    db_file = tmp_path / "live_mcp.db"
    env = {**os.environ, "NOPEEK_DB_PATH": str(db_file)}
    env.pop("NOPEEK_PUBLIC_URL", None)

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8768"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Poll /health until ready
        with httpx2.Client(trust_env=False, timeout=2.0) as probe:
            for _ in range(30):
                try:
                    if probe.get("http://127.0.0.1:8768/health").status_code == 200:
                        break
                except Exception:
                    time.sleep(0.15)

        async def run_mcp_session() -> None:
            async with httpx2.AsyncClient(
                trust_env=False,
                timeout=10.0,
                headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "custom.nopeek.app"},
            ) as http_client:
                async with streamable_http_client(
                    "http://127.0.0.1:8768/mcp", http_client=http_client
                ) as (read, write):
                    async with ClientSession(read, write) as session:
                        init = await session.initialize()
                        assert init.server_info.name == "NoPeek"

                        tools_result = await session.list_tools()
                        by_name = {t.name: t for t in tools_result.tools}
                        assert set(by_name.keys()) == {
                            "create_quote_room",
                            "update_draft_room",
                            "get_room_status",
                            "get_quotes",
                            "list_rooms",
                        }
                        assert by_name["get_quotes"].annotations.read_only_hint is True
                        assert by_name["create_quote_room"].annotations.read_only_hint is False

                        # 1. Past unlock_at returns self-correcting server UTC hint
                        bad_time = await session.call_tool(
                            "create_quote_room",
                            {
                                "title": "Old Deadline Test",
                                "line_items": [{"name": "Item", "quantity": 1}],
                                "unlock_at": "2024-01-01T00:00:00Z",
                            },
                        )
                        assert bad_time.is_error is True
                        assert "Current server UTC time" in bad_time.content[0].text

                        # 2. Resilient LLM input coercion: ₹ symbol, stringified line_items, comma quantity, CSV vendor string
                        create_res = await session.call_tool(
                            "create_quote_room",
                            {
                                "title": "Elevator AMC Renewal",
                                "currency": "₹",
                                "line_items": json.dumps(
                                    [
                                        {
                                            "name": "Annual preventive maintenance",
                                            "unit": "sq ft",
                                            "quantity": "4,500",
                                        }
                                    ]
                                ),
                                "vendor_names": "Alpha Elevators, Beta Lifts, Gamma Tech",
                                "unlock_at": "   ",
                            },
                        )
                        assert create_res.is_error is False
                        created = json.loads(create_res.content[0].text)
                        assert created["currency"] == "INR"
                        assert created["edit_url"].startswith("https://custom.nopeek.app/#room=")
                        assert created["vendor_count"] == 3

                        # 3. update_draft_room works while draft and normalizes full URL as room_id
                        upd = await session.call_tool(
                            "update_draft_room",
                            {
                                "room_id": created["edit_url"],
                                "title": "Elevator AMC & Safety Audit",
                            },
                        )
                        assert upd.is_error is False
                        assert json.loads(upd.content[0].text)["title"] == "Elevator AMC & Safety Audit"

                        # 4. get_room_status accepts full URL and returns line_items + edit_url
                        status_res = await session.call_tool(
                            "get_room_status",
                            {"room_id": created["edit_url"]},
                        )
                        assert status_res.is_error is False
                        status_json = json.loads(status_res.content[0].text)
                        assert status_json["line_items"][0]["quantity"] == 4500.0
                        assert status_json["edit_url"].startswith("https://custom.nopeek.app/#room=")

                        # Seal via REST and verify MCP update_draft_room and get_quotes both refuse cleanly
                        owner_tok = created["edit_url"].split("owner=")[1]
                        seal_r = await http_client.post(
                            f"http://127.0.0.1:8768/api/rooms/{created['room_id']}/seal?owner_token={owner_tok}"
                        )
                        assert seal_r.status_code == 200

                        refused_upd = await session.call_tool(
                            "update_draft_room",
                            {"room_id": created["room_id"], "title": "Post-seal edit"},
                        )
                        assert refused_upd.is_error is True

                        # Concurrent parallel MCP calls (WAL mode / busy_timeout safety)
                        c1, c2, c3 = await asyncio.gather(
                            session.call_tool("get_quotes", {"room_id": created["room_id"]}),
                            session.call_tool("get_room_status", {"room_id": created["room_id"]}),
                            session.call_tool("list_rooms", {}),
                        )
                        assert c1.is_error is True
                        assert "403 SEALED" in c1.content[0].text
                        assert c2.is_error is False
                        assert c3.is_error is False
                        listed_json = json.loads(c3.content[0].text)
                        assert listed_json["count"] == 1
                        assert listed_json["rooms"][0]["id"] == created["room_id"]

                        # Verify MCP Prompts & Resources primitives also work over live HTTP
                        prompts_res = await session.list_prompts()
                        assert "normalize_rfq_scope" in {p.name for p in prompts_res.prompts}
                        prompt_out = await session.get_prompt(
                            "normalize_rfq_scope", {"raw_notes": "Paint 500 sqft"}
                        )
                        assert "create_quote_room" in prompt_out.messages[0].content.text

                        tmpl_res = await session.list_resource_templates()
                        assert "nopeek://room/{room_id}" in {
                            t.uri_template for t in tmpl_res.resource_templates
                        }
                        manifest_res = await session.read_resource(f"nopeek://room/{created['room_id']}")
                        manifest_json = json.loads(manifest_res.contents[0].text)
                        assert manifest_json["room_id"] == created["room_id"]
                        assert manifest_json["audit_chain"]["valid"] is True

        asyncio.run(run_mcp_session())
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_demo_seed_and_static_ui(client: TestClient) -> None:
    index_res = client.get("/")
    assert index_res.status_code == 200
    assert "NoPeek" in index_res.text

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    assert "NoPeek Frontend Application" in js_res.text
    assert "Quote with confidence" in js_res.text
    assert "Why businesses prefer NoPeek" in js_res.text
    assert "How NoPeek delivers" in js_res.text

    seed_res = client.post("/api/demo/seed")
    assert seed_res.status_code == 201
    room = seed_res.json()
    assert room["status"] == "sealed"
    assert room["quotes"] is None
    assert sum(1 for v in room["vendor_slots"] if v["submitted"]) == 2

    # Unlock and verify Apex vs Metro (excluded scaffolding)
    unlocked = client.post(f"/api/rooms/{room['id']}/fast-forward").json()
    quotes = unlocked["quotes"]
    assert quotes[0]["vendor_name"] == "Apex Coatings"
    assert quotes[0]["computed_total"] == 184500.0
    assert quotes[0]["is_compliant"] is True
    assert quotes[1]["vendor_name"] == "Metro Painters"
    assert quotes[1]["computed_total"] == 162000.0
    assert quotes[1]["is_compliant"] is False
    assert "Bamboo / steel safety scaffolding" in quotes[1]["missing_mandatory_items"]

