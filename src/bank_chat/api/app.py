"""API locale della chat web e ciclo di vita delle sessioni demo."""

import argparse
import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from bank_chat.backend.banking import Profile
from bank_chat.backend.database.sqlite import DEFAULT_DB
from bank_chat.backend.mcp_server import Reference
from bank_chat.harness.ai_model import ModelSettings, load_settings
from bank_chat.harness.harness import Harness, Turn
from bank_chat.harness.session import DEMO_PROFILES, open_session

COOKIE = "bank_chat_demo"
IDLE_SECONDS = 30 * 60
MAX_SESSIONS = 8
LOGGER = logging.getLogger(__name__)


class OpenChat(BaseModel):
    """Selezione di un profilo sintetico prima di aprire la sessione."""

    model_config = ConfigDict(extra="forbid")
    profile: str


class Message(BaseModel):
    """Domanda di chat, con gli stessi limiti dell’harness."""

    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]


class Decision(BaseModel):
    """Riferimento e decisione separati dal canale dei messaggi."""

    model_config = ConfigDict(extra="forbid")
    reference: Reference
    confirmed: StrictBool


class ChatInfo(BaseModel):
    """Informazioni di apertura ricavate dal profilo e dall’orologio del server."""

    profile: Profile
    opened_at: datetime
    context: str


class ChatState(BaseModel):
    """Contesto e ultimo esito utili quando il browser ricarica la pagina."""

    chat: ChatInfo
    pending: Turn | None
    decision: Turn | None


@dataclass
class WebSession:
    """Risorse e accesso seriale alla sessione di un solo browser."""

    ready: asyncio.Future[tuple[Harness, ChatInfo]]
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    touched: float = field(default_factory=monotonic)
    pending: Turn | None = None
    decision: Turn | None = None

    async def serve(self, customer: str, db: Path, logs: Path, settings: ModelSettings) -> None:
        """Apre e chiude il trasporto nello stesso task, come richiesto da AnyIO."""
        try:
            async with open_session(customer, db, logs, settings) as (harness, _):
                info = ChatInfo(
                    profile=await harness.profile(),
                    opened_at=datetime.now(UTC),
                    context=secrets.token_urlsafe(16),
                )
                if not self.ready.done():
                    self.ready.set_result((harness, info))
                await self.stop.wait()
        except Exception:
            LOGGER.exception("Errore nella sessione MCP web")
            if not self.ready.done():
                self.ready.set_exception(
                    HTTPException(503, "Sessione demo non disponibile. Verifica il database.")
                )
        finally:
            self.closed.set()


def create_app(
    db: Path = DEFAULT_DB,
    config: Path = Path("config.toml"),
    logs: Path = Path("logs"),
    frontend: Path | None = None,
) -> FastAPI:
    """Configura l’API con il database, la configurazione e i log della demo."""
    sessions: dict[str, WebSession] = {}

    async def close_session(token: str) -> None:
        """Rimuove la sessione prima di aspettare la chiusura delle risorse."""
        session = sessions.pop(token, None)
        if session is not None:
            async with session.lock:
                session.stop.set()
                await session.closed.wait()

    async def clean_idle() -> None:
        """Rilascia i processi MCP delle sessioni abbandonate."""
        while True:
            await asyncio.sleep(60)
            now = monotonic()
            for token, session in list(sessions.items()):
                if not session.lock.locked() and now - session.touched >= IDLE_SECONDS:
                    await close_session(token)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Legge il TOML all’avvio e chiude le chat allo spegnimento."""
        app.state.settings = load_settings(config)
        async with asyncio.TaskGroup() as tasks:
            app.state.tasks = tasks
            cleaner = tasks.create_task(clean_idle())
            try:
                yield
            finally:
                cleaner.cancel()
                for token in list(sessions):
                    await close_session(token)

    app = FastAPI(title="Assistente bancario demo", lifespan=lifespan)

    @app.middleware("http")
    async def api_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Applica le regole delle risposte API servite allo stesso indirizzo della chat."""
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Origine della richiesta non consentita."}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def current_session(request: Request) -> AsyncIterator[WebSession]:
        """Usa il cookie opaco e garantisce un turno o una decisione alla volta."""
        token = request.cookies.get(COOKIE, "")
        session = sessions.get(token)
        if session is None:
            raise HTTPException(401, "Sessione terminata. Scegli di nuovo un conto demo.")
        async with session.lock:
            if (
                sessions.get(token) is not session
                or session.closed.is_set()
                or not session.ready.done()
                or session.ready.cancelled()
                or monotonic() - session.touched >= IDLE_SECONDS
            ):
                raise HTTPException(401, "Sessione terminata. Scegli di nuovo un conto demo.")
            session.touched = monotonic()
            try:
                yield session
            finally:
                session.touched = monotonic()

    async def same_chat(
        request: Request, session: Annotated[WebSession, Depends(current_session)]
    ) -> WebSession:
        """Evita che una scheda rimasta sul vecchio conto agisca sul nuovo profilo."""
        _, chat = await session.ready
        if request.headers.get("x-chat-context") != chat.context:
            raise HTTPException(409, "Il profilo è cambiato. Ricarica la pagina per riprendere.")
        return session

    @app.get("/api/profiles")
    async def profiles() -> dict[str, str]:
        """Espone le scelte sintetiche della schermata iniziale."""
        return DEMO_PROFILES

    @app.post("/api/session", status_code=201)
    async def start(body: OpenChat, request: Request, response: Response) -> ChatInfo:
        """Avvia un processo MCP per il profilo selezionato e legge il saluto."""
        if body.profile not in DEMO_PROFILES:
            raise HTTPException(400, "Profilo demo non disponibile.")
        await close_session(request.cookies.get(COOKIE, ""))
        if len(sessions) >= MAX_SESSIONS:
            raise HTTPException(503, "Troppe sessioni aperte. Riprova tra poco.")
        token = secrets.token_urlsafe(32)
        session = WebSession(asyncio.get_running_loop().create_future())
        sessions[token] = session
        app.state.tasks.create_task(session.serve(body.profile, db, logs, app.state.settings))
        try:
            _, info = await session.ready
        except (Exception, asyncio.CancelledError):
            await close_session(token)
            raise
        response.set_cookie(
            COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https"
        )
        return info

    @app.get("/api/session")
    async def info(
        session: Annotated[WebSession, Depends(current_session)],
    ) -> ChatState:
        """Ripristina conto, proposta e ultimo esito dopo un ricaricamento."""
        _, chat = await session.ready
        return ChatState(chat=chat, pending=session.pending, decision=session.decision)

    @app.delete("/api/session", status_code=204)
    async def end(
        request: Request, response: Response, session: Annotated[WebSession, Depends(same_chat)]
    ) -> None:
        """Termina la sessione e rimuove il cookie dal browser."""
        # La dipendenza tiene già il lock della sessione durante la chiusura.
        sessions.pop(request.cookies.get(COOKIE, ""), None)
        session.stop.set()
        await session.closed.wait()
        response.delete_cookie(COOKIE)

    @app.post("/api/messages")
    async def send(body: Message, session: Annotated[WebSession, Depends(same_chat)]) -> Turn:
        """Invia una domanda allo stesso harness usato dalla CLI."""
        harness, _ = await session.ready
        session.pending = None
        result = await harness.run(body.text)
        if result.pending_reference:
            session.pending = result
        return result

    @app.post("/api/transfer/decision")
    async def decide(body: Decision, session: Annotated[WebSession, Depends(same_chat)]) -> Turn:
        """Conferma o annulla il riepilogo conservato nella sessione."""
        harness, _ = await session.ready
        result = await harness.decide(body.reference, confirmed=body.confirmed)
        if session.pending and session.pending.pending_reference == body.reference:
            session.pending = None
            session.decision = result
        return result

    @app.get("/api/receipts/{reference}")
    async def receipt(
        reference: Reference, session: Annotated[WebSession, Depends(same_chat)]
    ) -> Turn:
        """Cerca una ricevuta usando solo il conto collegato alla sessione."""
        harness, _ = await session.ready
        result = await harness.recover_receipt(reference)
        if (
            result.status == "booked"
            and session.decision
            and session.decision.receipt_reference == reference
        ):
            session.decision = result
        return result

    if frontend is not None and frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    else:

        @app.get("/", include_in_schema=False)
        async def frontend_missing() -> Response:
            """Indica come compilare la UI quando si avvia l’API da sola."""
            return Response(
                "Interfaccia web da compilare. Esegui npm --prefix frontend/web run build "
                "e riavvia bank-chat-web.",
                status_code=503,
                media_type="text/plain",
            )

    return app


def main() -> None:
    """Avvia la demo web localmente, con accesso LAN esplicito per le prove da telefono."""
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--logs", type=Path, default=Path("logs"))
    args = parser.parse_args()
    if not args.db.is_file():
        parser.exit(1, "Database assente. Esegui bank-chat-seed.\n")
    uvicorn.run(
        create_app(args.db, args.config, args.logs, Path("frontend/web/dist")),
        host=args.host,
        port=args.port,
        access_log=False,
    )


if __name__ == "__main__":
    main()
