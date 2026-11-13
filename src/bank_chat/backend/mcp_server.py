"""Server FastMCP locale per un singolo profilo demo."""

import argparse
import hmac
import os
import secrets
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from bank_chat.backend.banking import (
    BankError,
    Banking,
    Beneficiary,
    Profile,
    Transfer,
    TransferDetails,
    TransferReceipt,
)

SECRET_ENV = "BANK_CHAT_CONFIRMATION_KEY"
Currency = Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")]
Amount = Annotated[str, Field(max_length=16)]
Reference = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class Result(BaseModel):
    """Esito strutturato di un’operazione, leggibile anche dal client CLI."""

    ok: bool
    message: str
    reference: str | None = None
    profile: Profile | None = None
    transfer: TransferDetails | None = None
    beneficiaries: list[Beneficiary] | None = None
    receipt: TransferReceipt | None = None


def build_server(path: Path, customer_id: str, confirm_key: str) -> FastMCP:
    """Registra gli strumenti per il cliente fissato prima delle chiamate MCP."""
    server = FastMCP("Banca Demo", log_level="WARNING")
    banking = Banking(path, customer_id)
    pending: Transfer | None = None

    def reply(operation: Callable[[], str | TransferReceipt]) -> Result:
        """Traduce errori di dominio in risultati senza dettagli interni."""
        try:
            result = operation()
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        if isinstance(result, TransferReceipt):
            return Result(ok=True, message=result.text(), receipt=result)
        return Result(ok=True, message=result)

    @server.tool()
    def get_profile() -> Result:
        """Fornisce nome e conto mascherato del cliente corrente."""
        try:
            profile = banking.profile()
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        return Result(ok=True, message=profile.name, profile=profile)

    @server.tool()
    def get_balance() -> Result:
        """Restituisce il saldo del cliente della sessione."""
        return reply(banking.balance)

    @server.tool()
    def get_account_iban() -> Result:
        """Legge l’IBAN del proprio conto. Usalo per richieste come «Sai dirmi il mio IBAN?»."""
        return reply(banking.account_iban)

    @server.tool()
    def list_beneficiaries() -> Result:
        """Elenca i nomi e gli IBAN nella rubrica del cliente della sessione."""
        try:
            contacts = banking.beneficiaries()
        except sqlite3.Error:
            return Result(
                ok=False,
                message="Rubrica non disponibile. Esegui bank-chat-seed --upgrade.",
            )
        if not contacts:
            return Result(ok=True, message="La tua rubrica è vuota.", beneficiaries=[])
        lines = ["La tua rubrica"] + [f"{contact.name} · {contact.iban}" for contact in contacts]
        return Result(ok=True, message="\n".join(lines), beneficiaries=contacts)

    @server.tool()
    def list_movements(
        limit: Annotated[int, Field(ge=1, le=20)] = 5, reference: Reference | None = None
    ) -> Result:
        """Mostra gli ultimi movimenti o cerca la ricevuta per riferimento esatto."""
        return reply(lambda: banking.movements(limit, reference))

    @server.tool()
    def get_atm_fees(network: Literal["own", "other"] | None = None) -> Result:
        """Cerca commissioni di prelievo. own è ATM della banca, other di altre banche."""
        return reply(lambda: banking.atm_fees(network))

    @server.tool()
    def get_bank_info(topic: Literal["assistenza", "orari"]) -> Result:
        """Consulta i canali di assistenza oppure gli orari degli sportelli."""
        return reply(lambda: banking.info(topic))

    @server.tool()
    def get_exchange_rate(base: Currency = "EUR", quote: Currency = "USD") -> Result:
        """Mostra quante unità di quote equivalgono a una unità di base."""
        return reply(lambda: banking.exchange(base, quote))

    @server.tool()
    def convert_currency(amount: Amount, base: Currency, quote: Currency) -> Result:
        """Converte amount espresso nella valuta base verso la valuta quote."""
        return reply(lambda: banking.exchange(base, quote, amount))

    @server.tool()
    def preview_transfer(
        iban: Annotated[str, Field(max_length=64)],
        beneficiary: Annotated[str, Field(max_length=80)],
        amount: Amount,
    ) -> Result:
        """Prepara il riepilogo di un bonifico in EUR con dati dichiarati dal cliente."""
        nonlocal pending
        pending = None
        try:
            pending = banking.preview(secrets.token_hex(16), iban, beneficiary, amount)
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        return Result(
            ok=True,
            message=pending.summary(),
            reference=pending.reference,
            transfer=pending.details(),
        )

    @server.tool()
    def execute_transfer(reference: Reference, authorization: str) -> Result:
        """Registra la proposta con l’autorizzazione della conferma esplicita."""
        nonlocal pending
        expected = hmac.digest(confirm_key.encode(), reference.encode(), "sha256").hex()
        if not confirm_key or not secrets.compare_digest(authorization.encode(), expected.encode()):
            return Result(ok=False, message="Conferma non autorizzata.")
        proposal = None
        if pending and pending.reference == reference:
            proposal, pending = pending, None
        return reply(lambda: banking.execute(reference, proposal))

    return server


def main() -> None:
    """Avvia il processo MCP locale lasciando lo stdout al protocollo."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--customer", required=True)
    args = parser.parse_args()
    build_server(args.db, args.customer, os.environ.get(SECRET_ENV, "")).run(transport="stdio")


if __name__ == "__main__":
    main()
