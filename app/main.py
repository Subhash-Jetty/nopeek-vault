"""FastAPI application entrypoint serving the UI, REST API, and Remote MCP endpoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app import vault
from app.database import init_db
from app.mcp_server import build_mcp_starlette_app, mcp_server
from app.models import (
    AwardRoomRequest,
    CreateRoomRequest,
    SubmitBidRequest,
    UpdateRoomRequest,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _handle_vault_error(exc: vault.VaultError) -> HTTPException:
    if isinstance(exc, vault.VaultNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, vault.VaultSealedError):
        return HTTPException(
            status_code=403,
            detail={
                "refused": True,
                "code": "403_SEALED",
                "message": str(exc),
                "unlock_at": exc.unlock_at,
                "remaining_seconds": exc.remaining_seconds,
                "submitted_count": exc.submitted_count,
                "total_vendors": exc.total_vendors,
            },
        )
    if isinstance(exc, vault.VaultPermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


def create_app() -> FastAPI:
    """Construct the FastAPI application with mounted Remote MCP Streamable HTTP route."""
    mcp_starlette = build_mcp_starlette_app()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_db()
        if os.getenv("NOPEEK_AUTO_SEED") == "1" and not vault.list_rooms():
            vault.seed_demo_room()
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(
        title="NoPeek",
        description="Zero-AI, time-locked sealed-quote procurement vault connected via Remote MCP.",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id", "Mcp-Protocol-Version"],
    )

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": "NoPeek", "ai_inside": False}

    @app.get("/api/config")
    def get_config(request: Request) -> dict[str, Any]:
        forwarded_proto = request.headers.get("x-forwarded-proto")
        forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if forwarded_host:
            scheme = forwarded_proto or request.url.scheme or "http"
            base_url = f"{scheme}://{forwarded_host}".rstrip("/")
        else:
            base_url = str(request.base_url).rstrip("/")
        return {
            "base_url": base_url,
            "mcp_url": f"{base_url}/mcp",
            "ai_inside": False,
        }

    @app.get("/api/rooms")
    def api_list_rooms() -> list[dict[str, Any]]:
        return vault.list_rooms()

    @app.post("/api/rooms", status_code=201)
    def api_create_room(req: CreateRoomRequest) -> dict[str, Any]:
        try:
            return vault.create_room(req, created_via="web")
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.post("/api/demo/seed", status_code=201)
    def api_seed_demo() -> dict[str, Any]:
        return vault.seed_demo_room()

    @app.get("/api/rooms/{room_id}")
    def api_get_room(room_id: str) -> dict[str, Any]:
        try:
            return vault.get_room_detail(room_id, include_quotes=True)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.patch("/api/rooms/{room_id}")
    def api_update_room(
        room_id: str,
        req: UpdateRoomRequest,
        owner_token: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            return vault.update_room(room_id, req, owner_token=owner_token)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.post("/api/rooms/{room_id}/seal")
    def api_seal_room(
        room_id: str,
        owner_token: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            return vault.seal_room(room_id, owner_token=owner_token)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.post("/api/rooms/{room_id}/fast-forward")
    def api_fast_forward(room_id: str) -> dict[str, Any]:
        try:
            return vault.fast_forward_unlock(room_id)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.get("/api/rooms/{room_id}/quotes")
    def api_get_quotes(room_id: str) -> dict[str, Any]:
        try:
            return vault.get_revealed_quotes(room_id)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.post("/api/rooms/{room_id}/award")
    def api_award_room(
        room_id: str,
        req: AwardRoomRequest,
        owner_token: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            return vault.award_room(room_id, req, owner_token=owner_token)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.get("/api/rooms/{room_id}/vendor/{invite_token}")
    def api_get_vendor_portal(room_id: str, invite_token: str) -> dict[str, Any]:
        try:
            return vault.get_vendor_portal_view(room_id, invite_token)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    @app.post("/api/rooms/{room_id}/vendor/{invite_token}")
    def api_submit_vendor_bid(
        room_id: str, invite_token: str, req: SubmitBidRequest
    ) -> dict[str, Any]:
        try:
            return vault.submit_vendor_bid(room_id, invite_token, req)
        except vault.VaultError as exc:
            raise _handle_vault_error(exc) from exc

    # Mount both /mcp and /mcp/ directly on FastAPI to avoid 307 trailing-slash redirects.
    for route in mcp_starlette.routes:
        app.router.routes.append(route)
        if getattr(route, "path", None) == "/mcp":
            app.router.routes.append(Route("/mcp/", endpoint=route.endpoint))

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    return app


app = create_app()
