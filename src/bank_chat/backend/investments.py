"""Listino sintetico, posizioni e ordini simulati del conto della sessione."""

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from bank_chat.backend.banking import BankError, Banking, decimal_amount, money
from bank_chat.backend.database import sqlite
from bank_chat.backend.database.sqlite import StockSide

StockOrderMode = Literal["budget_eur", "shares"]
SHARE_SCALE = 1_000_000
STOCK_FEE_CENTS = 0


class StockQuote(BaseModel):
    """Titolo, prezzo sintetico in centesimi di EUR e data della quotazione."""

    symbol: str
    name: str
    price_cents: int
    quoted_on: str

    def text(self) -> str:
        """Formatta nome, simbolo, prezzo per azione e data per il listino della chat."""
        return (
            f"{self.name} ({self.symbol}) · {money(self.price_cents)} per azione · {self.quoted_on}"
        )


class StockOrderDetails(BaseModel):
    """Dati pubblici del riepilogo, con quantità in milionesimi e importi in centesimi."""

    account: str
    symbol: str
    name: str
    quantity_micros: int
    price_cents: int
    fee_cents: int
    total_cents: int
    quoted_on: str
    expires_at: datetime


def shares_label(quantity_micros: int) -> str:
    """Converte quantity_micros da milionesimi di azione a testo per il cliente.

    Restituisce la quantità con la virgola decimale e la relativa unità.
    """
    quantity = format((Decimal(quantity_micros) / SHARE_SCALE).normalize(), "f").replace(".", ",")
    unit = "azione" if quantity_micros == SHARE_SCALE else "azioni"
    return f"{quantity} {unit}"


def stock_quantity_micros(value: str) -> int:
    """Converte un numero di azioni positivo in milionesimi senza perdita di precisione.

    Value accetta virgola o punto e fino a sei decimali. Solleva BankError per
    formato, precisione o quantità non validi.
    """
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,6})?", value):
        raise BankError("Indica un numero positivo di azioni con al massimo sei decimali.")
    quantity = int(Decimal(value.replace(",", ".")) * SHARE_SCALE)
    if quantity <= 0:
        raise BankError("Il numero di azioni deve essere positivo.")
    return quantity


def stock_value_cents(quantity_micros: int, price_cents: int) -> int:
    """Calcola il controvalore in centesimi da quantità in milionesimi e prezzo unitario.

    Il prodotto è in milionesimi di centesimo. Da mezzo centesimo si arrotonda in alto.
    """
    return (quantity_micros * price_cents + SHARE_SCALE // 2) // SHARE_SCALE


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
    side: StockSide = "buy"

    def details(self) -> StockOrderDetails:
        """Restituisce i dati dell’ordine in attesa con il numero di conto mascherato.

        Usa quantità, quotazione, totale e scadenza già fissati nell’istanza.
        Espone la commissione prevista per le azioni senza modificare l’ordine.
        """
        return StockOrderDetails(
            account=f"•••{self.account_id[-3:]}",
            symbol=self.symbol,
            name=self.name,
            quantity_micros=self.quantity_micros,
            price_cents=self.price_cents,
            fee_cents=STOCK_FEE_CENTS,
            total_cents=self.total_cents,
            quoted_on=self.quoted_on,
            expires_at=self.expires_at,
        )

    def summary(self) -> str:
        """Mostra conto, titolo, quantità, prezzo e addebito o accredito da confermare."""
        action, cash_flow = (
            ("vendita", "accreditare") if self.side == "sell" else ("acquisto", "addebitare")
        )
        return (
            f"Riepilogo {action} · Conto •••{self.account_id[-3:]}\n"
            f"{self.name} ({self.symbol}) · {shares_label(self.quantity_micros)}\n"
            f"Prezzo per azione: {money(self.price_cents)} · Quotazione del {self.quoted_on}\n"
            f"Totale da {cash_flow}: {money(self.total_cents)} · "
            f"Commissioni: {money(STOCK_FEE_CENTS)}\n"
            "Il riepilogo è valido per tre minuti."
        )


@dataclass(frozen=True)
class StockReceipt:
    """Riferimento persistito e testo della ricevuta per CLI e chat web."""

    reference: str
    text: str


def stock_receipt_from_row(row: sqlite3.Row) -> StockReceipt:
    """Costruisce la ricevuta dalla riga che unisce ordine, titolo e conto.

    Restituisce il riferimento e il testo con il saldo disponibile al momento
    della lettura. Il prezzo e il totale provengono dall'ordine registrato.
    """
    reference = row["reference"]
    action, cash_flow = (
        ("Vendita registrata", "Accredito")
        if row["amount_cents"] > 0
        else ("Acquisto registrato", "Addebito")
    )
    return StockReceipt(
        reference,
        f"{action}. Riferimento: {reference}\n"
        f"{row['name']} ({row['symbol']}) · {shares_label(row['quantity_micros'])}\n"
        f"Prezzo per azione: {money(row['price_cents'])}\n"
        f"{cash_flow} totale: {money(row['total_cents'])}\n"
        f"Saldo disponibile: {money(row['balance_cents'])}",
    )


class Investments:
    """Usa il conto autorizzato da Banking per preventivi e registrazioni."""

    def __init__(self, banking: Banking) -> None:
        """Conserva il servizio associato a cliente e database della sessione."""
        self.banking = banking

    def catalogue(self) -> list[StockQuote]:
        """Legge il listino comune dal database del servizio bancario della sessione.

        Restituisce le quotazioni ordinate per nome, anche se il listino è vuoto.
        Solleva BankError se la demo deve essere aggiornata. Gli errori SQLite
        si propagano al server MCP.
        """
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            return [StockQuote.model_validate(dict(row)) for row in sqlite.stocks(connection)]

    def portfolio(self) -> str:
        """Mostra quantità e controvalore sintetico delle azioni del conto della sessione.

        Deriva le posizioni dai soli ordini registrati del cliente. Restituisce
        il riepilogo testuale, anche per un portafoglio vuoto. Solleva BankError
        se il conto o il registro degli ordini non è disponibile.
        """
        with sqlite.connect(self.banking.path) as connection:
            account = self.banking.account(connection)
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Portafoglio non disponibile. Esegui bank-chat-seed --upgrade.")
            positions = sqlite.stock_positions(connection, account["id"])
        if not positions:
            return "Nel tuo portafoglio non ci sono azioni."
        lines = ["Azioni che possiedi · Valori al prezzo di listino"]
        lines.extend(
            f"{row['name']} ({row['symbol']}) · {shares_label(row['owned_micros'])}"
            f" · Valore: {money(stock_value_cents(row['owned_micros'], row['price_cents']))}"
            for row in positions
        )
        return "\n".join(lines)

    def preview(
        self,
        reference: str,
        stock: str,
        mode: StockOrderMode,
        amount: str,
        *,
        side: StockSide = "buy",
    ) -> StockOrder:
        """Calcola un riepilogo senza scritture, valido per tre minuti.

        Il server genera reference. Stock è il nome o il simbolo del titolo.
        Amount è un valore numerico come testo. Mode distingue controvalore in
        EUR e numero di azioni. Side indica acquisto o vendita.

        Restituisce uno StockOrder per il conto della sessione. BankError
        segnala dati non validi, titolo o catalogo assente oppure fondi o titoli
        insufficienti. Il preventivo non riserva fondi o azioni.
        """
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            account = self.banking.account(connection)
            quote = sqlite.stock(connection, stock.strip())
            positions = (
                sqlite.stock_positions(connection, account["id"], quote["symbol"])
                if side == "sell" and quote is not None
                else []
            )
        if quote is None:
            raise BankError("Titolo non presente nel catalogo delle azioni disponibili.")
        price = quote["price_cents"]
        owned = positions[0]["owned_micros"] if positions else 0
        if mode == "budget_eur":
            requested_cents = int(decimal_amount(amount) * 100)
            # La divisione intera approssima la quantità per difetto al milionesimo.
            quantity = requested_cents * SHARE_SCALE // price
            if side == "sell":
                available_cents = stock_value_cents(owned, price)
                if requested_cents > available_cents:
                    raise BankError(
                        f"Valore insufficiente. Puoi vendere fino a {money(available_cents)}."
                    )
                # Quando l'importo coincide con il valore dell'intera posizione,
                # vendiamo anche l'eventuale frazione residua dovuta all'arrotondamento.
                if requested_cents == available_cents:
                    quantity = owned
            elif requested_cents > account["balance_cents"]:
                raise BankError(f"Saldo insufficiente per investire {money(requested_cents)}.")
        else:
            quantity = stock_quantity_micros(amount)
            if side == "buy" and quantity % SHARE_SCALE:
                raise BankError("Per un acquisto a quantità, indica un numero intero di azioni.")
        if side == "sell" and quantity > owned:
            raise BankError(f"Azioni insufficienti. Disponibilità: {shares_label(owned)}.")
        total = stock_value_cents(quantity, price)
        if not total:
            raise BankError("Il controvalore dell'ordine è inferiore a un centesimo.")
        if side == "buy" and total > account["balance_cents"]:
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
            side,
        )

    def receipt(self, reference: str) -> StockReceipt | None:
        """Cerca una ricevuta sul conto della sessione, anche dopo un riavvio.

        Reference identifica l'ordine da cercare nel conto risolto da Banking.
        Restituisce la ricevuta oppure None per un riferimento assente o un
        database precedente all'estensione. Un conto assente causa BankError.
        """
        with sqlite.connect(self.banking.path) as connection:
            if not sqlite.stock_catalog_exists(connection):
                return None
            account = self.banking.account(connection)
            row = sqlite.stock_receipt(connection, account["id"], reference)
        return stock_receipt_from_row(row) if row is not None else None

    def execute(self, reference: str, proposal: StockOrder | None) -> StockReceipt:
        """Registra l'ordine confermato oppure restituisce la ricevuta già registrata.

        Il server verifica la firma di reference prima di chiamare il metodo.
        Proposal è il riepilogo conservato in memoria, oppure None in caso di
        conferma ripetuta. Restituisce una StockReceipt con il saldo disponibile.

        Nella stessa transazione controlla conto, scadenza, quotazione e
        disponibilità, poi registra ordine, movimento e saldo. BankError segnala un rifiuto.
        Un errore SQLite si propaga e provoca il rollback.
        """
        with sqlite.connect(self.banking.path, write=True) as connection:
            account = self.banking.account(connection)
            if not sqlite.stock_catalog_exists(connection):
                raise BankError("Catalogo azioni non disponibile. Esegui bank-chat-seed --upgrade.")
            # La ricevuta persistita permette di rispondere a una conferma ripetuta
            # anche dopo che il server ha consumato il riepilogo in memoria.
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
                raise BankError("Riepilogo non disponibile o scaduto. Prepara un nuovo ordine.")
            # Se il listino è cambiato, il cliente deve vedere e confermare un nuovo totale.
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
                side=proposal.side,
            ):
                if proposal.side == "sell":
                    raise BankError(
                        "Azioni insufficienti. Disponibilità variata dopo il riepilogo."
                    )
                raise BankError("Saldo insufficiente. Non è stato registrato alcun addebito.")
            booked = sqlite.stock_receipt(connection, account["id"], reference)
            if booked is None:
                raise RuntimeError("Ricevuta dell'ordine assente dopo la registrazione.")
            return stock_receipt_from_row(booked)
