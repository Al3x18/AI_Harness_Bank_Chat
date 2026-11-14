"""Avvio del trasporto MCP e del log condiviso da terminale e API."""

import asyncio
import logging
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import gmtime

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bank_chat.backend.mcp_server import SECRET_ENV
from bank_chat.harness.ai_model import ModelSettings, OllamaModel
from bank_chat.harness.harness import Harness

DEMO_PROFILES = {"CL001": "Conto Base", "CL002": "Conto Plus"}


@asynccontextmanager
async def open_session(
    customer: str, db: Path, log_dir: Path, settings: ModelSettings
) -> AsyncIterator[tuple[Harness, Path]]:
    """Apre un harness e un processo MCP dedicati al singolo profilo.

    Parametri:
        customer: identificativo del cliente demo, fissato per tutta la sessione.
        db: percorso del database esistente passato al processo MCP.
        log_dir: cartella in cui creare il log testuale della sessione.
        settings: configurazione validata del modello locale.
    Fornisce:
        Nel blocco async with, una coppia (harness pronto, percorso del log).
    Effetti:
        Crea una chiave temporanea per le conferme e avvia un processo MCP.
        All’uscita chiude trasporto, modello e file di log, anche dopo un errore.
        Errori di avvio e timeout si propagano al chiamante.
    """
    key = secrets.token_urlsafe(32)
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "bank_chat.backend.mcp_server",
            "--db",
            str(db.resolve()),
            "--customer",
            customer,
        ],
        env={SECRET_ENV: key},
    )
    path, handler = session_log(log_dir)
    # Ogni sessione ha un logger proprio per evitare di mescolare i turni dei clienti.
    logger = logging.Logger("bank_chat.session", level=logging.INFO)
    logger.addHandler(handler)
    try:
        model = OllamaModel(settings)
        try:
            logger.info("Inizio sessione demo | modello %s", settings.name)
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(reader, writer) as mcp,
            ):
                async with asyncio.timeout(10):
                    await mcp.initialize()
                yield Harness(model, mcp, key, logger), path
        finally:
            await model.close()
    finally:
        logger.info("Fine sessione demo")
        handler.close()


def session_log(directory: Path) -> tuple[Path, logging.FileHandler]:
    """Crea il file di sessione con marcature orarie UTC.

    Parametri:
        directory: cartella dei log, creata se non esiste.
    Restituisce:
        Coppia (percorso del TXT, FileHandler aperto) con date espresse in UTC.
        Il chiamante deve collegare il gestore al logger e poi chiuderlo.
    Effetti:
        Crea un nuovo file senza sovrascriverne uno esistente; gli errori di
        accesso al filesystem si propagano al chiamante.
    """
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S")
    path = directory / f"{stamp}_{secrets.token_hex(3)}.txt"
    handler = logging.FileHandler(path, mode="x", encoding="utf-8")
    formatter = logging.Formatter(
        "%(asctime)s UTC | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    formatter.converter = gmtime
    handler.setFormatter(formatter)
    return path, handler
