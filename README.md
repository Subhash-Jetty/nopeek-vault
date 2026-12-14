# NoPeek — Time-Locked Sealed-Quote Vault (Zero AI Inside)

**Three quotes, sealed until the deadline. Not even you—or Claude—can peek.**

NoPeek separates **semantic structuring** (performed on the user's own Claude plan via Remote MCP) from **deterministic enforcement** (performed on a zero-AI server acting as an impartial escrow vault).

---

## Architecture & Security Guarantees

```text
  User's Claude Account                     NoPeek Server (Zero AI Inside)
  [Semantic Compiler]   ──HTTPS (/mcp)──▶   [FastMCP + FastAPI + SQLite WAL]
                                               ├─ Time-Lock Guard (403 SEALED before deadline)
  External Vendors      ──Private Link──▶      ├─ SHA-256 Commit Receipts (+ 128-bit CSPRNG nonce)
                                               ├─ Median Outlier & Mandatory Exclusion Checks
  Buyer / Committee     ──Browser UI───▶       └─ SHA-256 Hash-Chained Immutable Audit Log
```

* **Zero AI Inside:** Zero OpenAI, Anthropic, or LLM API keys anywhere (`/health` reports `"ai_inside": false`).
* **Full MCP Server Primitives (`/mcp`):** Stateless Streamable HTTP endpoint implementing **Tools** (`create_quote_room`, `update_draft_room`, `get_room_status`, `get_quotes`, `list_rooms` with `ToolAnnotations`), **Resources** (`nopeek://room/{room_id}` non-sensitive manifest), and **Prompts** (`normalize_rfq_scope`).
* **Server-Enforced `403 SEALED` Refusal:** Calling `get_quotes` from Claude or REST before `unlock_at` strictly refuses access and appends a `PEEK_REFUSED` event to the hash chain.
* **Cryptographic Bid Receipts (`SHA-256`):** Each vendor's submission is bound with a server-held 128-bit secret nonce revealed only at unlock, allowing client-side Web Crypto verification in the browser.
* **Hash-Chained Audit Ledger:** Every state transition links to its predecessor (`prev_hash` $\rightarrow$ `entry_hash`) and exposes live chain verification + one-click `.json` proof bundle export.
* **Deterministic Outlier & Exclusion Analysis:** Automatically flags skipped mandatory items and unit prices deviating >50% below or >2x above the peer median across bidders.

---

## Run Locally (Windows PowerShell)

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000` in your browser and click **Launch Live Demo**.

Run automated tests (unit, cryptographic tamper detection, outlier math, and live `mcp.ClientSession` integration):
```powershell
.\.venv\Scripts\python.exe -m pytest -v -p no:cacheprovider
```

---

## Connect to Claude (Remote MCP)

> **Note:** Claude connects to custom remote MCP URLs from Anthropic's cloud, so use your public HTTPS URL (e.g., Render deployment).

1. Open `https://claude.ai` and go to **Settings -> Connectors** (or **Plugins -> Add**).
2. Select **Add custom connector**, name it **NoPeek**, and paste `https://<your-public-domain>/mcp`.
3. In any chat, open **+ -> Connectors** and toggle **NoPeek** on.
4. Prompt Claude with any messy scope (e.g., *"Create a NoPeek quote room to waterproof and repaint a 4,500 sq ft hostel facade with crack filling, primer, 2 coats paint, and scaffolding for Apex Coatings, Metro Painters, and Kaveri Civil Works."*).
5. Open the returned `edit_url` in NoPeek, tweak items, and seal the vault.
