"""Interfaccia a terminale e avvio del processo MCP della sessione demo."""

import argparse
import asyncio
import sqlite3
from pathlib import Path

from bank_chat.backend.database.sqlite import DEFAULT_DB
from bank_chat.harness.ai_model import load_settings
from bank_chat.harness.harness import Harness
from bank_chat.harness.session import DEMO_PROFILES, open_session

HELP = (
    "Puoi consultare saldo, IBAN del conto, movimenti, rubrica, commissioni ATM, "
    "assistenza, cambi, listino e portafoglio azioni.\n"
    "Puoi preparare e confermare bonifici, acquisti e vendite di azioni simulati.\n"
    "Comandi: /aiuto, /ricevuta <riferimento>, /esci."
)


def choose_profile() -> str:
    """Seleziona il profilo demo prima di avviare l’harness."""
    choices = {str(index): code for index, code in enumerate(DEMO_PROFILES, start=1)}
    for index, code in choices.items():
        print(f"{index}. Profilo {DEMO_PROFILES[code]}")
    while True:
        choice = input("Profilo demo > ").strip()
        if choice in choices:
            return choices[choice]
        print("Inserisci il numero di uno dei profili elencati.")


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
                        if result.transfer:
                            operation = "il bonifico simulato"
                        elif result.stock_side == "sell":
                            operation = "la vendita simulata"
                        else:
                            operation = "l’acquisto simulato"
                        answer = input(f"Confermi {operation}? [s/N] > ")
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
    print("Banca Demo — ambiente universitario con dati e operazioni di prova.")
    customer = choose_profile()
    async with open_session(customer, args.db, args.logs, settings) as (harness, path):
        profile = await harness.profile()
        print(f"Ciao, {profile.name}. Cosa posso fare per te?")
        print(f"Comandi: /aiuto e /esci. Log: {path}\n")
        try:
            await conversation(harness)
        except (EOFError, KeyboardInterrupt):
            print()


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
