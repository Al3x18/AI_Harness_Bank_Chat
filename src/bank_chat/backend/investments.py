"""Listino sintetico e acquisti simulati addebitati sul conto della sessione."""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from bank_chat.backend.banking import BankError, Banking, decimal_amount, money
from bank_chat.backend.database import sqlite

StockOrderMode = Literal["budget_eur", "shares"]
SHARE_SCALE = 1_000_000


def shares_label(quantity_micros: int) -> str:
    """Formatta una quantità in milionesimi di azione con la virgola decimale."""
    return format((Decimal(quantity_micros) / SHARE_SCALE).normalize(), "f").replace(".", ",")


@dataclass(frozen=True)
class StockOrder:
    """Quantità, quotazione e totale immutabili del riepilogo da confermare."""

    reference: str
    account_id: str
    symbol: str
    name: str
    quantity_micros: int
    price_cents: int
    total_cents: int
    quoted_on: str
    expires_at: datetime

    def summary(self) -> str:
        """Restituisce conto, titolo, quantità, prezzo e addebito della proposta in memoria."""
        return (
            f"Riepilogo acquisto simulato · Conto •••{self.account_id[-3:]}\n"
            f"{self.name} ({self.symbol}) · {shares_label(self.quantity_micros)} azioni\n"
            f"Prezzo per azione: {money(self.price_cents)} (sintetico, {self.quoted_on})\n"
            f"Totale da addebitare: {money(self.total_cents)} · Commissioni: 0,00 EUR\n"
            "Il riepilogo è valido per tre minuti."
        )


@dataclass(frozen=True)
class StockReceipt:
    """Riferimento persistito e testo della ricevuta per CLI e chat web."""

    reference: str
    text: str


def stock_receipt_from_row(row: sqlite3.Row) -> StockReceipt:
    """Formatta l'ordine registrato e il saldo disponibile al momento della lettura."""
    reference = row["reference"]
    return StockReceipt(
        reference,
        f"Acquisto simulato registrato. Riferimento: {reference}\n"
        f"{row['name']} ({row['symbol']}) · {shares_label(row['quantity_micros'])} azioni\n"
        f"Prezzo per azione: {money(row['price_cents'])}\n"
        f"Addebito totale: {money(row['total_cents'])}\n"
        f"Saldo disponibile: {money(row['balance_cents'])}",
    )


class Investments:
    """Usa il conto autorizzato da Banking per preventivi e registrazioni."""

    def __init__(self, banking: Banking) -> None:
        """Conserva il servizio associato a cliente e database della sessione."""
        self.banking = banking

    def catalogue(self) -> str:
        """Legge nome, simbolo, prezzo sintetico in EUR e data per ogni titolo disponibile."""
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            stocks = sqlite.stocks(connection)
        if not stocks:
            return "Il catalogo demo non contiene azioni disponibili."
        lines = ["Azioni disponibili nella demo · Prezzi sintetici"]
        lines.extend(
            f"{row['name']} ({row['symbol']}) · {money(row['price_cents'])} "
            f"per azione · {row['quoted_on']}"
            for row in stocks
        )
        return "\n".join(lines)

    def preview(self, reference: str, stock: str, mode: StockOrderMode, amount: str) -> StockOrder:
        """Calcola un riepilogo senza scritture, valido per tre minuti.

        Il riferimento proviene dal server. Cerca stock per nome o simbolo.
        Amount indica un budget EUR o una quantità intera secondo mode.
        Il budget compra frazioni arrotondate per difetto al milionesimo;
        l'addebito è arrotondato al centesimo più vicino. BankError segnala
        dati non validi, catalogo assente o fondi insufficienti.
        """
        requested = decimal_amount(amount)
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            account = self.banking.account(connection)
            quote = sqlite.stock(connection, stock.strip())
        if quote is None:
            raise BankError("Titolo non presente nel catalogo delle azioni disponibili.")
        price = quote["price_cents"]
        if mode == "budget_eur":
            budget_cents = int(requested * 100)
            if budget_cents > account["balance_cents"]:
                raise BankError(f"Saldo insufficiente per investire {money(budget_cents)}.")
            quantity = budget_cents * SHARE_SCALE // price
        else:
            if requested != requested.to_integral_value():
                raise BankError("Per un acquisto a quantità, indica un numero intero di azioni.")
            quantity = int(requested) * SHARE_SCALE
        total = (quantity * price + SHARE_SCALE // 2) // SHARE_SCALE
        if not total:
            raise BankError("Importo troppo piccolo per acquistare una frazione di azione.")
        if total > account["balance_cents"]:
            raise BankError(f"Saldo insufficiente per acquistare le azioni ({money(total)}).")
        return StockOrder(
            reference,
            account["id"],
            quote["symbol"],
            quote["name"],
            quantity,
            price,
            total,
            quote["quoted_on"],
            datetime.now(UTC) + timedelta(minutes=3),
        )

    def receipt(self, reference: str) -> StockReceipt | None:
        """Cerca una ricevuta sul conto della sessione, anche dopo un riavvio.

        Restituisce None se il riferimento non è presente o il database demo è
        precedente all'estensione. La lettura non modifica lo stato.
        """
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                return None
            account = self.banking.account(connection)
            row = sqlite.stock_receipt(connection, account["id"], reference)
        return stock_receipt_from_row(row) if row is not None else None

    def execute(self, reference: str, proposal: StockOrder | None) -> StockReceipt:
        """Registra l'ordine confermato oppure restituisce la ricevuta già registrata.

        Usa il riferimento firmato e la proposta conservata dal server. Nella stessa
        transazione controlla titolarità, scadenza, quotazione e saldo, poi registra
        ordine, movimento e addebito. BankError segnala un rifiuto. Un errore SQLite
        si propaga e provoca il rollback.
        """
        with sqlite.connect(self.banking.path, write=True) as connection:
            account = self.banking.account(connection)
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            previous = sqlite.stock_receipt(connection, account["id"], reference)
            if previous is not None:
                return stock_receipt_from_row(previous)
            now = datetime.now(UTC)
            if (
                proposal is None
                or proposal.reference != reference
                or proposal.account_id != account["id"]
                or now >= proposal.expires_at
            ):
                raise BankError("Riepilogo non disponibile o scaduto. Prepara un nuovo acquisto.")
            quote = sqlite.stock(connection, proposal.symbol)
            if quote is None or (quote["price_cents"], quote["quoted_on"]) != (
                proposal.price_cents,
                proposal.quoted_on,
            ):
                raise BankError("La quotazione è cambiata. Prepara e conferma un nuovo riepilogo.")
            if not sqlite.book_stock_order(
                connection,
                account["id"],
                reference,
                proposal.symbol,
                proposal.quantity_micros,
                proposal.price_cents,
                proposal.total_cents,
                now.isoformat(timespec="seconds"),
            ):
                raise BankError("Saldo insufficiente. Non è stato registrato alcun addebito.")
            booked = sqlite.stock_receipt(connection, account["id"], reference)
            if booked is None:
                raise RuntimeError("Ricevuta dell'acquisto assente dopo la registrazione.")
            return stock_receipt_from_row(booked)
