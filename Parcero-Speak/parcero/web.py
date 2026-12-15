"""Loopback-only web client. No file browser, external assets or live transcript."""

from __future__ import annotations

import argparse
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pipecat.runner.types import SmallWebRTCRunnerArguments
from pipecat.transports.smallwebrtc.request_handler import (
    ConnectionMode,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from parcero.config import Settings, data_dir
from parcero.scenes import Plan, menu

HERE = Path(__file__).parent


class Offer(BaseModel):
    sdp: str
    plan: Plan


def create_app(bot):
    rtc = SmallWebRTCRequestHandler(connection_mode=ConnectionMode.SINGLE)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await rtc.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if (origin and origin != f"http://{request.headers['host']}") or (
            request.method == "POST" and request.headers.get("x-parcero") != "1"
        ):
            return PlainTextResponse("Local requests only", 403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; media-src 'self' blob:; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/")
    async def page():
        return FileResponse(HERE / "live.html")

    @app.get("/live.js")
    async def script():
        return FileResponse(HERE / "live.js", media_type="text/javascript")

    @app.get("/menu")
    async def options():
        cfg = Settings.from_env()
        return {**menu(data_dir()), "minutes": cfg.session_minutes, "name": cfg.partner_name}

    @app.post("/offer")
    async def offer(payload: Offer, background_tasks: BackgroundTasks):
        async def accept(connection):
            args = SmallWebRTCRunnerArguments(webrtc_connection=connection, body=payload.plan)
            background_tasks.add_task(bot, args)

        return await rtc.handle_web_request(
            SmallWebRTCRequest(sdp=payload.sdp, type="offer"), accept
        )

    @app.get("/finished/{stamp}/{item}")
    async def finished(stamp: str, item: str):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}(?:_[0-9]+)?", stamp):
            raise HTTPException(404)
        folder = data_dir() / "sessions" / stamp
        path = folder / "meta.json"
        if not path.exists():
            raise HTTPException(404)
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"status": "closing"}
        closed = meta.get("status") == "closed"
        reviewed = (folder / "next.json").is_file()
        if item == "status":
            status = "closing"
            if closed:
                status = "reviewing" if meta.get("review_expected") else "saved"
                if reviewed:
                    status = "ready"
                elif (folder / "review_failed").exists():
                    status = "failed"
            return {
                "status": status,
                "practice": reviewed
                and meta.get("user_turns", 0) > 0
                and "<article>" in (folder / "practice.html").read_text(encoding="utf-8"),
            }
        if not closed or not reviewed or item not in ("practice.html", "session.wav", "review.md"):
            raise HTTPException(404)
        if not (folder / item).is_file():
            raise HTTPException(404)
        return FileResponse(
            folder / item,
            media_type={"review.md": "text/plain", "session.wav": "audio/wav"}.get(item),
        )

    return app


def serve(bot):
    parser = argparse.ArgumentParser(description="Parcero local voice practice")
    parser.add_argument("--host", choices=["127.0.0.1", "localhost"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--transport", "-t", choices=["webrtc"], default="webrtc")
    args = parser.parse_args()
    print(f"Open http://{args.host}:{args.port} in Chrome. Press Ctrl+C to stop.", flush=True)
    uvicorn.run(create_app(bot), host=args.host, port=args.port, access_log=False)
