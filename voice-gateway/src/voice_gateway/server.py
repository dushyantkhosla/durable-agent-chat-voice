"""FastAPI entry point: static UI, conversation proxy, health, and /voice WebSocket."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .audio_vad import FRAME_MS, INPUT_SAMPLE_RATE, create_vad_backend
from .config import Settings
from .mock_agent import MockAgentBridge
from .pi_bridge import AgentBridge, PiDurableBridge, PiDurableError
from .protocol import dumps
from .session import VoiceSession
from .stt import STTEngine, create_stt_engine
from .tts import OUTPUT_SAMPLE_RATE, TTSEngine, create_tts_engine

log = logging.getLogger("voice_gateway")

SESSION_COOKIE = "agent_session"
_SESSION_COOKIE_SUFFIX = "agent-blueprint-session"


def session_cookie_value(token: str) -> str:
    """Derive the opaque session cookie value the app sets after login."""
    return hashlib.sha256(f"{token}:{_SESSION_COOKIE_SUFFIX}".encode()).hexdigest()


def _cookie_value(cookie_header: str | None, name: str) -> str | None:
    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"')
    return None


def is_authenticated(settings: Settings, cookie_header: str | None) -> bool:
    """Check the shared session cookie.

    Fail closed: with no token configured only mock/demo mode is open; the real
    gateway denies every request until PWA_AUTH_TOKEN (or its legacy alias
    PI_DURABLE_TOKEN) is set.
    """
    token = settings.pi_durable_token
    if not token:
        return settings.mock_agent
    candidate = _cookie_value(cookie_header, SESSION_COOKIE)
    if not candidate:
        return False
    expected = session_cookie_value(token)
    return hmac.compare_digest(candidate.encode(), expected.encode())


class WebSocketTransport:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self._closed = False

    async def receive(self) -> dict[str, Any] | bytes | None:
        message = await self.websocket.receive()
        if message.get("type") == "websocket.disconnect":
            return None
        data = message.get("bytes")
        if data is not None:
            return data
        text = message.get("text")
        if text is None:
            return None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"type": "_invalid_json"}
        return parsed if isinstance(parsed, dict) else {"type": "_invalid_frame"}

    async def send_json(self, frame: dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            await self.websocket.send_text(dumps(frame))
        except Exception:
            self._closed = True
            raise

    async def send_bytes(self, data: bytes) -> None:
        if self._closed:
            return
        try:
            await self.websocket.send_bytes(data)
        except Exception:
            self._closed = True
            raise


def _resolve_static_dir(settings: Settings) -> Path:
    candidates: list[Path] = []
    if settings.static_dir:
        candidates.append(settings.static_dir)
    candidates.append(Path.cwd() / "static")
    candidates.append(Path(__file__).resolve().parents[2] / "static")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return candidates[0].resolve()


def create_app(
    settings: Settings | None = None,
    *,
    bridge: AgentBridge | None = None,
    stt: STTEngine | None = None,
    tts: TTSEngine | None = None,
    vad_factory: Any | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    bridge = bridge or (
        MockAgentBridge(tool_delay=settings.mock_tool_delay)
        if settings.mock_agent
        else PiDurableBridge(settings)
    )
    stt = stt or create_stt_engine(settings)
    tts = tts or create_tts_engine(settings)
    if vad_factory is None:
        vad_factory = lambda: create_vad_backend(settings)  # noqa: E731
    static_dir = _resolve_static_dir(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not settings.pi_durable_token and not settings.mock_agent:
            log.warning(
                "PWA_AUTH_TOKEN (or legacy alias PI_DURABLE_TOKEN) is not set: "
                "voice gateway auth is locked (fail-closed); conversation routes "
                "and /voice will reject all requests until it is configured."
            )
        await bridge.start()
        log.info(
            "Voice Gateway ready — agent=%s transport=%s stt=%s tts=%s barge-in=%s",
            bridge.name,
            "mock" if settings.mock_agent else settings.transport,
            getattr(stt, "name", "?"),
            getattr(tts, "name", "?"),
            settings.barge_in_mode,
        )
        try:
            yield
        finally:
            await bridge.close()

    app = FastAPI(title="Voice Gateway", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.bridge = bridge
    app.state.stt = stt
    app.state.tts = tts
    app.state.vad_factory = vad_factory
    app.state.static_dir = static_dir
    app.state.active_conversations: dict[int, str] = {}
    app.state.conversation_lock = asyncio.Lock()

    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        index_file = static_dir / "index.html"
        if not index_file.is_file():
            return JSONResponse({"error": "Voice Gateway UI is not installed"}, status_code=404)
        return FileResponse(index_file, media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    async def health():
        try:
            agent_health = await asyncio.wait_for(bridge.health(), timeout=3.0)
        except Exception as exc:
            agent_health = {"ok": False, "error": str(exc)}
        return {
            "status": "ok",
            "ready": True,
            "service": "voice-gateway",
            "agent": getattr(bridge, "name", "agent"),
            "mock_agent": settings.mock_agent,
            "agent_ok": bool(agent_health.get("ok")),
            "agent_health": agent_health,
            "transport": "mock" if settings.mock_agent else settings.transport,
            "engines": {
                "stt": stt.status(),
                "tts": tts.status(),
            },
            "barge_in_mode": settings.barge_in_mode,
            "sample_rates": {"input": INPUT_SAMPLE_RATE, "output": OUTPUT_SAMPLE_RATE},
        }

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/api/config")
    async def public_config():
        return {
            "service": "voice-gateway",
            "agent": "Mock Agent" if settings.mock_agent else settings.agent_name,
            "mock_agent": settings.mock_agent,
            "barge_in_mode": settings.barge_in_mode,
            "sample_rates": {"input": INPUT_SAMPLE_RATE, "output": OUTPUT_SAMPLE_RATE},
            "slow_cue_seconds": settings.slow_cue_seconds if settings.slow_cue_enabled else None,
            "input_frame_ms": FRAME_MS,
        }

    def require_auth(request: Request) -> JSONResponse | None:
        if is_authenticated(settings, request.headers.get("cookie")):
            return None
        return JSONResponse({"error": "Authentication required"}, status_code=401)

    @app.get("/api/conversations")
    async def list_conversations(request: Request):
        unauthorized = require_auth(request)
        if unauthorized is not None:
            return unauthorized
        try:
            conversations = await bridge.list_conversations()
        except PiDurableError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        return {"conversations": [c.as_dict() for c in conversations]}

    @app.post("/api/conversations", status_code=201)
    async def create_conversation(request: Request):
        unauthorized = require_auth(request)
        if unauthorized is not None:
            return unauthorized
        try:
            conversation = await bridge.create_conversation()
        except PiDurableError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        return conversation.as_dict()

    @app.websocket("/voice")
    async def voice_socket(websocket: WebSocket):
        if not is_authenticated(settings, websocket.headers.get("cookie")):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        transport = WebSocketTransport(websocket)
        connection_token = uuid.uuid4().hex
        registered_id: int | None = None
        try:
            raw_id = websocket.query_params.get("conversation_id")
            if raw_id:
                try:
                    conversation_id = int(raw_id)
                    if conversation_id <= 0:
                        raise ValueError
                except ValueError:
                    await transport.send_json(
                        {"type": "error", "message": "conversation_id must be a positive integer", "recoverable": False}
                    )
                    await websocket.close(code=4400)
                    return
                try:
                    existing = await bridge.list_conversations()
                except PiDurableError as exc:
                    await transport.send_json(
                        {"type": "error", "message": f"Agent unavailable: {exc}", "recoverable": False}
                    )
                    await websocket.close(code=1011)
                    return
                if not any(c.id == conversation_id for c in existing):
                    await transport.send_json(
                        {"type": "error", "message": "Conversation not found", "recoverable": False, "code": "conversation_not_found"}
                    )
                    await websocket.close(code=4404)
                    return
            else:
                try:
                    conversation_id = (await bridge.create_conversation()).id
                except PiDurableError as exc:
                    await transport.send_json(
                        {"type": "error", "message": f"Could not create a conversation: {exc}", "recoverable": False}
                    )
                    await websocket.close(code=1011)
                    return

            async with app.state.conversation_lock:
                if conversation_id in app.state.active_conversations:
                    in_use = True
                else:
                    in_use = False
                    app.state.active_conversations[conversation_id] = connection_token
                    registered_id = conversation_id
            if in_use:
                await transport.send_json(
                    {
                        "type": "error",
                        "message": "This conversation already has an active voice/text session. Close the other tab and reconnect.",
                        "recoverable": False,
                        "code": "conversation_in_use",
                    }
                )
                await websocket.close(code=4409)
                return

            session = VoiceSession(
                transport=transport,
                conversation_id=conversation_id,
                settings=settings,
                bridge=bridge,
                stt=stt,
                tts=tts,
                vad_factory=vad_factory,
                greet=websocket.query_params.get("greet") == "1",
            )
            await session.run()
            try:
                await websocket.close(code=1000)
            except Exception:
                pass
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.exception("Voice WebSocket failed: %s", exc)
            try:
                await transport.send_json(
                    {"type": "error", "message": "Unexpected gateway error", "recoverable": False}
                )
                await websocket.close(code=1011)
            except Exception:
                pass
        finally:
            if registered_id is not None:
                async with app.state.conversation_lock:
                    if app.state.active_conversations.get(registered_id) == connection_token:
                        app.state.active_conversations.pop(registered_id, None)

    return app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pi Durable Voice Gateway")
    parser.add_argument("--mock-agent", action="store_true", help="Use the built-in deterministic mock agent")
    parser.add_argument("--host", default=None, help="Bind host (overrides VOICE_GATEWAY_HOST)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (overrides VOICE_GATEWAY_PORT)")
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Auto-reload on source changes (dev container bind-mounted src; needs import-string app)",
    )
    return parser


def cli(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    overrides: dict[str, Any] = {}
    if args.mock_agent:
        overrides["mock_agent"] = True
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if overrides:
        settings = settings.with_overrides(**overrides)
    if args.reload:
        uvicorn.run(
            "voice_gateway.server:create_app",
            factory=True,
            reload=True,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level,
            ws="websockets-sansio",
        )
        return
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        ws="websockets-sansio",
    )


if __name__ == "__main__":
    cli()
