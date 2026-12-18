"""FastAPI web server exposing SSE telemetry, operator controls, and review reports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from src.engine import NightManagerEngine
from src.review.report import generate_post_run_markdown

_STATIC_DIR = Path(__file__).parent / "static"
_FRONTEND_DIST_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class ModeRequest(BaseModel):
    mode: Literal["LIVE", "DRY_RUN", "PAUSED"]


class ManualAssignRequest(BaseModel):
    booking_id: str
    room: str
    force: bool = False


class ManualRoomRequest(BaseModel):
    room: str
    force: bool = False


class ManualReplyRequest(BaseModel):
    message_id: str
    text: str


def create_dashboard_app(engine: NightManagerEngine) -> FastAPI:
    """Construct the FastAPI dashboard application bound to `engine`."""
    app = FastAPI(title="Night Manager Operations Dashboard")
    dist_assets = _FRONTEND_DIST_DIR / "assets"
    if dist_assets.exists():
        app.mount("/assets", StaticFiles(directory=str(dist_assets)), name="assets")
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        dist_index = _FRONTEND_DIST_DIR / "index.html"
        if dist_index.exists():
            return dist_index.read_text(encoding="utf-8")
        return (_STATIC_DIR / "index.html").read_text(encoding="utf-8")

    @app.get("/api/state")
    def get_state() -> dict[str, object]:
        return engine.build_dashboard_snapshot()

    @app.get("/api/stream")
    async def stream_state() -> EventSourceResponse:
        queue = engine.subscribe()

        async def event_generator() -> AsyncIterator[dict[str, str]]:
            try:
                yield {"event": "snapshot", "data": json.dumps(engine.build_dashboard_snapshot())}
                while True:
                    try:
                        snap = await asyncio.wait_for(queue.get(), timeout=2.0)
                    except TimeoutError:
                        snap = engine.build_dashboard_snapshot()
                    yield {"event": "snapshot", "data": json.dumps(snap)}
            finally:
                engine.unsubscribe(queue)

        return EventSourceResponse(event_generator())

    @app.post("/api/mode")
    def set_mode(body: ModeRequest) -> dict[str, str]:
        engine.set_mode(body.mode)
        return {"mode": engine.mode_label}

    @app.post("/api/notices/{notice_id}/approve")
    async def approve_notice(notice_id: str) -> dict[str, object]:
        records = await engine.approve_notice(notice_id, auto=False)
        return {"approved": notice_id, "executed": len(records)}

    @app.post("/api/notices/{notice_id}/reject")
    def reject_notice(notice_id: str) -> dict[str, str]:
        engine.reject_notice(notice_id)
        return {"rejected": notice_id}

    @app.post("/api/manual/assign")
    async def manual_assign(body: ManualAssignRequest) -> dict[str, object]:
        ok, reasons, rec = await engine.manual_assign(
            booking_id=body.booking_id,
            room_id=body.room,
            force=body.force,
        )
        if not ok:
            raise HTTPException(status_code=400, detail={"reasons": reasons})
        return {"ok": True, "warnings": reasons, "decision": rec.model_dump(mode="json") if rec else None}

    @app.post("/api/manual/clean")
    async def manual_clean(body: ManualRoomRequest) -> dict[str, object]:
        ok, reasons, rec = await engine.manual_clean(room_id=body.room, force=body.force)
        if not ok:
            raise HTTPException(status_code=400, detail={"reasons": reasons})
        return {"ok": True, "warnings": reasons, "decision": rec.model_dump(mode="json") if rec else None}

    @app.post("/api/manual/repair")
    async def manual_repair(body: ManualRoomRequest) -> dict[str, object]:
        ok, reasons, rec = await engine.manual_repair(room_id=body.room, force=body.force)
        if not ok:
            raise HTTPException(status_code=400, detail={"reasons": reasons})
        return {"ok": True, "warnings": reasons, "decision": rec.model_dump(mode="json") if rec else None}

    @app.post("/api/manual/reply")
    async def manual_reply(body: ManualReplyRequest) -> dict[str, object]:
        ok, reasons, rec = await engine.manual_reply(message_id=body.message_id, text=body.text)
        if not ok:
            raise HTTPException(status_code=400, detail={"reasons": reasons})
        return {"ok": True, "decision": rec.model_dump(mode="json") if rec else None}

    @app.get("/api/review", response_class=PlainTextResponse)
    def get_review_markdown() -> str:
        return generate_post_run_markdown(
            store=engine.store,
            clock=engine.clock,
            run_label=f"Session ({engine.mode_label})",
        )

    return app
