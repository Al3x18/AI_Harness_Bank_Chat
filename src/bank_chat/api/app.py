"""API locale della chat web e ciclo di vita delle sessioni demo."""

import argparse
import asyncio
import logging
import secrets
import sqlite3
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
from bank_chat.backend.database.seed import DEMO_INITIAL_BALANCES
from bank_chat.backend.database.sqlite import DEFAULT_DB, account_plan_id, active_fees, connect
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


class ProfileOption(BaseModel):
    """Dati pubblici della demo per confrontare i profili prima di selezionarli."""

    id: str
    name: str
    starting_balance_cents: int
    transfer_fee_cents: int | None
    other_atm_fee_cents: int | None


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
        """Apre e chiude il trasporto nello stesso task, come richiesto da AnyIO.

        Parametri:
            customer: cliente demo cui dedicare il processo MCP.
            db: percorso del database esistente.
            logs: cartella dei log della sessione.
            settings: configurazione del modello letta all’avvio dell’API.
        Effetti:
            Pubblica harness e ChatInfo nella Future ready, poi attende l’evento stop.
            Al termine chiude le risorse e segnala closed. Restituisce None.
            Un errore iniziale viene comunicato attraverso ready come HTTP 503;
            gli altri errori vengono registrati. Il trasporto vive nello stesso task.
        """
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
    """Configura l’API con il database, la configurazione e i log della demo.

    Parametri:
        db: database da condividere tra le sessioni, ciascuna limitata al proprio cliente.
        config: TOML da leggere all’avvio per configurare Ollama.
        logs: cartella dei log testuali delle sessioni.
        frontend: cartella del build React; None abilita solo l’API e un avviso alla radice.
    Restituisce:
        Applicazione FastAPI con endpoint, controlli sulle richieste e ciclo di vita.
        Non avvia il server HTTP: se ne occupa main() tramite Uvicorn.
    """
    sessions: dict[str, WebSession] = {}

    async def close_session(token: str) -> None:
        """Rimuove la sessione prima di aspettare la chiusura delle risorse.

        Parametri:
            token: chiave opaca del cookie, usata per trovare la sessione in memoria.
        Effetti:
            Rimuove la sessione, attende il suo lock e segnala al task MCP di terminare.
            Attende la chiusura effettiva e restituisce None; token assenti non hanno effetto.
        """
        session = sessions.pop(token, None)
        if session is not None:
            async with session.lock:
                session.stop.set()
                await session.closed.wait()

    async def clean_idle() -> None:
        """Rilascia i processi MCP delle sessioni abbandonate.

        Non riceve parametri: usa il registro sessions della stessa applicazione.
        Ogni minuto chiude le sessioni inattive oltre IDLE_SECONDS, purché non occupate.
        Non produce risultati; resta attiva fino alla cancellazione durante lo spegnimento.
        """
        while True:
            await asyncio.sleep(60)
            now = monotonic()
            for token, session in list(sessions.items()):
                if not session.lock.locked() and now - session.touched >= IDLE_SECONDS:
                    await close_session(token)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Legge il TOML all’avvio e chiude le chat allo spegnimento.

        Parametri:
            app: applicazione FastAPI che avvia e arresta questo contesto asincrono.
        Fornisce:
            Il controllo al server mediante yield, senza un valore applicativo.
        Effetti:
            Carica il TOML, avvia il task di pulizia e conserva il gruppo dei task.
            All’uscita interrompe la pulizia e chiude tutte le sessioni MCP aperte.
        """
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
        """Applica le regole delle risposte API servite allo stesso indirizzo della chat.

        Parametri:
            request: richiesta HTTP, da cui ricavare percorso e origine dichiarata dal browser.
            call_next: funzione di FastAPI per proseguire verso il gestore della richiesta.
        Restituisce:
            La risposta del gestore, con Cache-Control: no-store per le API;
            HTTP 403 se una richiesta API dichiara un’origine cross-site.
            Le richieste ai file statici proseguono senza queste modifiche.
        """
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Origine della richiesta non consentita."}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def current_session(request: Request) -> AsyncIterator[WebSession]:
        """Usa il cookie opaco e garantisce un turno o una decisione alla volta.

        Parametri:
            request: richiesta HTTP contenente il cookie identificativo della sessione.
        Fornisce:
            WebSession valida alla dipendenza FastAPI, mantenendo il lock fino al termine
            della richiesta. Aggiorna l’orario dell’ultima attività anche in uscita.
        Errori:
            HTTP 401 se la sessione manca, è scaduta, chiusa o non più valida.
            Il lock impedisce di sovrapporre domande e decisioni della stessa chat.
        """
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
        """Evita che una scheda rimasta sul vecchio conto agisca sul nuovo profilo.

        Parametri:
            request: richiesta con X-Chat-Context della pagina che sta operando.
            session: sessione già verificata e bloccata dalla dipendenza current_session.
        Restituisce:
            La stessa WebSession, se il contesto della pagina coincide con quello attuale.
        Errori:
            HTTP 409 se il profilo è cambiato: una vecchia scheda non deve agire sul nuovo conto.
        """
        _, chat = await session.ready
        if request.headers.get("x-chat-context") != chat.context:
            raise HTTPException(409, "Il profilo è cambiato. Ricarica la pagina per riprendere.")
        return session

    @app.get("/api/profiles")
    async def profiles() -> dict[str, str]:
        """Espone le scelte sintetiche della schermata iniziale.

        Non riceve parametri né richiede una sessione già aperta.
        Restituisce il dizionario degli identificativi demo e dei nomi dei piani,
        serializzato in JSON per la selezione iniziale. Non legge saldi o altri dati privati.
        """
        return DEMO_PROFILES

    @app.get("/api/profile-options")
    def profile_options() -> list[ProfileOption]:
        """Espone saldo iniziale del seed e tariffe vigenti dei profili demo.

        Non riceve parametri né richiede una sessione. Legge il piano e le
        tariffe dal database configurato, senza consultare il saldo disponibile.
        Restituisce le opzioni della schermata iniziale oppure HTTP 503 se
        il database non è accessibile.
        """
        today = datetime.now(UTC).date().isoformat()
        options = []
        try:
            with connect(db) as connection:
                for customer_id, name in DEMO_PROFILES.items():
                    plan_id = account_plan_id(connection, customer_id)
                    if plan_id is None:
                        continue
                    transfer = active_fees(connection, plan_id, "transfer", today)
                    atm = active_fees(connection, plan_id, "atm", today)
                    options.append(
                        ProfileOption(
                            id=customer_id,
                            name=name,
                            starting_balance_cents=DEMO_INITIAL_BALANCES[customer_id],
                            transfer_fee_cents=next(
                                (
                                    fee["amount_cents"]
                                    for fee in transfer
                                    if fee["network"] == "online"
                                ),
                                None,
                            ),
                            other_atm_fee_cents=next(
                                (fee["amount_cents"] for fee in atm if fee["network"] == "other"),
                                None,
                            ),
                        )
                    )
        except sqlite3.Error as exc:
            raise HTTPException(503, "Database della demo non disponibile.") from exc
        return options

    @app.post("/api/session", status_code=201)
    async def start(body: OpenChat, request: Request, response: Response) -> ChatInfo:
        """Avvia un processo MCP per il profilo selezionato e legge il saluto.

        Parametri:
            body: OpenChat con il profilo demo selezionato.
            request: richiesta HTTP con l’eventuale cookie della sessione da sostituire.
            response: risposta su cui impostare il nuovo cookie HTTP-only.
        Restituisce:
            ChatInfo con nome, conto, apertura e contesto della pagina; stato HTTP 201.
        Effetti:
            Chiude la vecchia chat e avvia il processo MCP dedicato al nuovo profilo.
            HTTP 400 segnala un profilo sconosciuto; HTTP 503 indisponibilità o troppe sessioni.
            In caso di errore durante l’avvio rilascia la sessione appena creata.
        """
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
        """Ripristina conto, proposta e ultimo esito dopo un ricaricamento.

        Parametri:
            session: sessione del cookie verificata da current_session.
        Restituisce:
            ChatState con dati di apertura, proposta in attesa e ultima decisione.
            Permette di riprendere la schermata dopo un ricaricamento; non rigenera
            la cronologia visuale, che appartiene al browser.
        """
        _, chat = await session.ready
        return ChatState(chat=chat, pending=session.pending, decision=session.decision)

    @app.delete("/api/session", status_code=204)
    async def end(
        request: Request, response: Response, session: Annotated[WebSession, Depends(same_chat)]
    ) -> None:
        """Termina la sessione e rimuove il cookie dal browser.

        Parametri:
            request: richiesta con cookie della sessione da rimuovere.
            response: risposta dalla quale cancellare il cookie.
            session: sessione già verificata da same_chat, con lock acquisito.
        Effetti:
            Rimuove la sessione e attende la chiusura MCP senza acquisire di nuovo il lock.
            Restituisce None, tradotto da FastAPI in una risposta HTTP 204 senza corpo.
        """
        # La dipendenza tiene già il lock della sessione durante la chiusura.
        sessions.pop(request.cookies.get(COOKIE, ""), None)
        session.stop.set()
        await session.closed.wait()
        response.delete_cookie(COOKIE)

    @app.post("/api/messages")
    async def send(body: Message, session: Annotated[WebSession, Depends(same_chat)]) -> Turn:
        """Invia una domanda allo stesso harness usato dalla CLI.

        Parametri:
            body: Message con testo già validato e limitato a 1.500 caratteri.
            session: sessione del conto verificata da same_chat.
        Restituisce:
            Turn dell’harness, serializzato in JSON per la chat.
        Effetti:
            Sostituisce il riepilogo conservato nell’API se emerge una nuova proposta.
            Riusa l’harness della sessione; non interpreta autonomamente la domanda.
        """
        harness, _ = await session.ready
        session.pending = None
        result = await harness.run(body.text)
        if result.pending_reference:
            session.pending = result
        return result

    @app.post("/api/transfer/decision", include_in_schema=False)
    @app.post("/api/operations/decision")
    async def decide(body: Decision, session: Annotated[WebSession, Depends(same_chat)]) -> Turn:
        """Conferma o annulla il riepilogo conservato nella sessione.

        Parametri:
            body: Decision con riferimento della proposta e conferma booleana esplicita.
            session: sessione del conto verificata da same_chat.
        Restituisce:
            Turn con annullamento, rifiuto, ricevuta o esito incerto.
        Effetti:
            Delega la decisione all’harness e aggiorna proposta e ultimo esito dell’API
            per il riferimento in attesa. Una conferma ripetuta può risolvere un esito incerto.
        """
        harness, _ = await session.ready
        result = await harness.decide(body.reference, confirmed=body.confirmed)
        if session.pending and session.pending.pending_reference == body.reference:
            session.pending = None
            session.decision = result
        elif (
            session.decision
            and session.decision.status == "uncertain"
            and session.decision.receipt_reference == body.reference
            and result.status == "booked"
        ):
            session.decision = result
        return result

    @app.get("/api/receipts/{reference}")
    async def receipt(
        reference: Reference, session: Annotated[WebSession, Depends(same_chat)]
    ) -> Turn:
        """Cerca una ricevuta usando solo il conto collegato alla sessione.

        Parametri:
            reference: identificativo di 32 caratteri esadecimali da cercare nei movimenti.
            session: sessione del conto verificata da same_chat.
        Restituisce:
            Turn con ricevuta o esito ancora incerto, senza inviare una nuova scrittura.
        Effetti:
            Aggiorna l’ultima decisione conservata se il recupero conferma l'operazione.
        """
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
            """Indica come compilare la UI quando si avvia l’API da sola.

            Non riceve parametri: è il gestore della pagina iniziale senza build React.
            Restituisce una Response HTTP 503 in testo semplice con il comando di compilazione.
            Non compila o installa nulla e non modifica file.
            """
            return Response(
                "Interfaccia web da compilare. Esegui npm --prefix frontend/web run build "
                "e riavvia bank-chat-web.",
                status_code=503,
                media_type="text/plain",
            )

    return app


def main() -> None:
    """Avvia la demo web localmente, con accesso LAN esplicito per le prove da telefono.

    Non riceve parametri Python: legge --host, --port, --db, --config e --logs.
    Verifica che il database esista e avvia Uvicorn con API e build React locale.
    Resta in esecuzione fino all’arresto del server; al termine restituisce None.
    Se il DB manca termina con codice 1 e indica il comando per generarlo.
    """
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
