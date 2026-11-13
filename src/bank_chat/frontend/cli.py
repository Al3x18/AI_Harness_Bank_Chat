"""Interfaccia a terminale e avvio del processo MCP della sessione demo."""

import argparse
import asyncio
import logging
import secrets
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import gmtime

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bank_chat.backend.database.sqlite import DEFAULT_DB
from bank_chat.backend.mcp_server import SECRET_ENV
from bank_chat.harness.ai_model import OllamaModel, load_settings
from bank_chat.harness.harness import Harness

HELP = (
    "Puoi consultare saldo, movimenti, commissioni ATM, assistenza e cambi.\n"
    "Puoi anche preparare un bonifico in euro e decidere se confermarlo.\n"
    "Comandi: /aiuto, /ricevuta <riferimento>, /esci."
)


def choose_profile() -> str:
    """Seleziona il profilo demo prima di avviare l’harness."""
    print("1. Profilo Conto Base\n2. Profilo Conto Plus")
    choices = {"1": "CL001", "2": "CL002"}
    while True:
        choice = input("Profilo demo > ").strip()
        if choice in choices:
            return choices[choice]
        print("Inserisci il numero di uno dei profili elencati.")


def session_log(directory: Path) -> tuple[Path, logging.FileHandler]:
    """Crea il file TXT dedicato e configura orari in UTC."""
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


async def conversation(harness: Harness) -> None:
    """Legge i turni e raccoglie le conferme in un prompt dedicato."""
    while True:
        message = input("Cliente > ").strip()
        if not message:
            continue
        command, _, argument = message.partition(" ")
        match command.casefold():
            case "/esci" | "/exit":
                return
            case "/aiuto" | "/help":
                print(HELP)
            case "/ricevuta":
                if len(argument.strip()) != 32 or any(
                    char not in "0123456789abcdef" for char in argument.strip()
                ):
                    print("Indica il riferimento mostrato dalla demo.")
                    continue
                print(f"Assistente > {(await harness.recover_receipt(argument.strip())).text}\n")
            case _ if command.startswith(("/", "\\")):
                print("Comando sconosciuto. Usa /aiuto per visualizzare i comandi.")
            case _:
                result = await harness.run(message)
                print(f"Assistente > {result.text}\n")
                if result.pending_reference:
                    try:
                        answer = input("Confermi il bonifico simulato? [s/N] > ")
                    except (EOFError, KeyboardInterrupt):
                        await harness.decide(result.pending_reference, confirmed=False)
                        raise
                    decision = await harness.decide(
                        result.pending_reference, confirmed=answer.strip().casefold() in {"s", "sì"}
                    )
                    print(f"Assistente > {decision.text}\n")


async def application(args: argparse.Namespace) -> None:
    """Associa profilo, modello, log e trasporto alla stessa sessione."""
    settings = load_settings(args.config)
    print("Banca Demo — ambiente universitario con conti e bonifici simulati.")
    customer = choose_profile()
    key = secrets.token_urlsafe(32)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "bank_chat.backend.mcp_server",
            "--db",
            str(args.db.resolve()),
            "--customer",
            customer,
        ],
        env={SECRET_ENV: key},
    )
    path, handler = session_log(args.logs)
    logger = logging.getLogger("bank_chat.session")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    model = OllamaModel(settings)
    try:
        logger.info("Inizio sessione demo | modello %s", settings.name)
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as mcp:
                async with asyncio.timeout(10):
                    await mcp.initialize()
                harness = Harness(model, mcp, key, logger)
                print(f"Ciao, {await harness.profile_name()}. Cosa posso fare per te?")
                print(f"Comandi: /aiuto e /esci. Log: {path}\n")
                try:
                    await conversation(harness)
                except (EOFError, KeyboardInterrupt):
                    print()
    finally:
        try:
            await model.close()
        finally:
            logger.info("Fine sessione demo")
            logger.removeHandler(handler)
            handler.close()


def main() -> None:
    """Avvia la CLI con percorsi configurabili per la demo e le prove."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--logs", type=Path, default=Path("logs"))
    args = parser.parse_args()
    if not args.db.is_file():
        parser.exit(1, f"Database assente: {args.db}. Esegui bank-chat-seed.\n")
    try:
        asyncio.run(application(args))
    except (EOFError, KeyboardInterrupt):
        print()
    except (ValueError, sqlite3.Error, OSError, TimeoutError, ExceptionGroup) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "Controlla database e servizio MCP."
        parser.exit(1, f"Avvio della demo non riuscito. {message}\n")


if __name__ == "__main__":
    main()
