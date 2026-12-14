# NoPeek — Time-Locked Sealed-Quote Vault (Zero AI Inside)

**Three quotes, sealed until the deadline. Not even you—or Claude—can peek.**

NoPeek separates **semantic structuring** (done by the user's own Claude account via Remote MCP) from **deterministic enforcement** (done by a zero-AI server).

---

## Key Features
- **Zero AI Inside:** No OpenAI, Anthropic, or LLM API keys anywhere in this codebase.
- **Remote MCP Server (`/mcp`):** Stateless Streamable HTTP endpoint compatible with Claude Custom Connectors (`claude.ai`).
- **Human Review & Edit Before Sealing:** Inspect what Claude extracted, adjust quantities/mandatory flags/deadlines, and freeze scope before vendor links open.
- **Cryptographic Sealed Receipts (`SHA-256`):** Each vendor gets a commitment hash upon submission (with a 128-bit secret nonce revealed only at unlock) verifiable right inside the browser.
- **Server-Enforced Refusal:** Calling `get_quotes` from Claude before `unlock_at` strictly returns `403 SEALED` and logs the blocked peek in the immutable audit trail.
- **Apples-to-Apples Normalization & Award Governance:** Automatically flags excluded mandatory items and requires written justification when awarding a higher-priced bid.

---

## Run Locally (Windows PowerShell)

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000` in your browser and click **Try Live Demo**.

Run automated tests:
```powershell
.\.venv\Scripts\pytest.exe -v
```

---

## Connect to Claude (Remote MCP)

> **Important:** Claude connects to custom remote MCP URLs from Anthropic's cloud, so your `/mcp` URL must be reachable over **public HTTPS** (for example, deployed on Render/Railway or tunneled via `cloudflared` / `ngrok`).

1. Open `https://claude.ai` and go to **Settings -> Connectors** (or **Plugins -> Add**).
2. Select **Add custom connector**, name it **NoPeek**, and paste `https://<your-public-domain>/mcp`.
3. In any chat, open **+ -> Connectors** and toggle **NoPeek** on.
4. Prompt Claude with any messy scope (e.g., *"Create a NoPeek quote room to waterproof and repaint a 4,500 sq ft hostel facade with crack filling, primer, 2 coats paint, and scaffolding for Apex Coatings, Metro Painters, and Kaveri Civil Works."*).
5. Open the returned `edit_url` in NoPeek, tweak items, and seal the vault.
