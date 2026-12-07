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
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from bank_chat.backend.banking import (
    BankError,
    Banking,
    Beneficiary,
    Profile,
    RateUnavailable,
    ReceiptUnavailable,
    Transfer,
    TransferDetails,
    TransferReceipt,
)
from bank_chat.backend.database.sqlite import StockSide
from bank_chat.backend.investments import (
    Investments,
    StockOrder,
    StockOrderDetails,
    StockOrderMode,
    StockQuote,
    StockReceipt,
)

SECRET_ENV = "BANK_CHAT_CONFIRMATION_KEY"
Currency = Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")]
Amount = Annotated[str, Field(max_length=16)]
Reference = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
StockName = Annotated[str, Field(min_length=1, max_length=40)]
WholeShares = Annotated[int, Field(gt=0, le=999_999_999)]


class Result(BaseModel):
    """Esito strutturato di un’operazione, con un codice per tassi non disponibili."""

    ok: bool
    message: str
    reference: str | None = None
    profile: Profile | None = None
    transfer: TransferDetails | None = None
    beneficiaries: list[Beneficiary] | None = None
    receipt: TransferReceipt | None = None
    receipt_reference: str | None = None
    stocks: list[StockQuote] | None = None
    stock_side: StockSide | None = None
    stock_order: StockOrderDetails | None = None
    error_code: Literal["rate_unavailable"] | None = None


def build_server(path: Path, customer_id: str, confirm_key: str) -> FastMCP:
    """Registra gli strumenti per il cliente fissato prima delle chiamate MCP.

    Parametri:
        path: file SQLite usato dalle operazioni bancarie.
        customer_id: cliente associato al processo; i tool non possono cambiarlo.
        confirm_key: segreto condiviso con l’harness per verificare le conferme.
    Restituisce:
        FastMCP con gli strumenti registrati, ancora da avviare con run().
        Ogni server conserva una sola proposta in attesa, separata dal database.
    """

    # Il decoratore @mcp_server.tool() registra la funzione nel server FastMCP
    # così l’harness può scoprirla e invocarla tramite MCP

    # 1. Registrazione. Quando viene eseguita build_server(), il decoratore registra get_balance.
    # FastMCP usa il nome della funzione, la docstring come descrizione e le annotazioni di tipo
    # per costruire gli schemi dei dati.

    # 2. Scoperta. L’harness chiama list_tools() e riceve il catalogo degli strumenti.
    # Decide quali presentare al modello. Nel progetto, get_balance è tra quelli consentiti.
    # list_tools() è una funzione fornita da FastMCP ed è chiamata
    # dall'harness [catalog = (await self.mcp.list_tools()).tools] nella funzione respond()

    # 3. Esecuzione. Se il cliente chiede «Quanto ho sul conto?»,
    # il modello può proporre get_balance.
    # L’harness controlla la proposta e invia call_tool("get_balance", {}).
    # A quel punto FastMCP esegue la funzione e restituisce il risultato all’harness.

    # Il decoratore rende quindi la funzione disponibile via MCP.
    # È l’harness a decidere quando chiamarla e quali strumenti far vedere al modello.
    mcp_server = FastMCP("Demo Home Banking ChatBot", log_level="WARNING")
    read_only = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
    preview_only = ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
    )

    banking = Banking(path, customer_id)
    investments = Investments(banking)
    pending: Transfer | StockOrder | None = None

    def reply(operation: Callable[[], str | TransferReceipt | StockReceipt]) -> Result:
        """Traduce errori di dominio in risultati senza dettagli interni.

        Parametri:
            operation: funzione senza argomenti che esegue l’operazione bancaria richiesta.
        Restituisce:
            Result con messaggio ed eventuale ricevuta. Traduce BankError e sqlite3.Error
            in ok=False senza esporre dettagli interni del database.
            Gli altri errori si propagano; gli effetti dipendono dall’operazione ricevuta.
        """
        try:
            result = operation()
        except RateUnavailable as exc:
            return Result(ok=False, message=str(exc), error_code="rate_unavailable")
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        if isinstance(result, TransferReceipt):
            return Result(ok=True, message=result.text(), receipt=result)
        if isinstance(result, StockReceipt):
            return Result(ok=True, message=result.text, receipt_reference=result.reference)
        return Result(ok=True, message=result)

    def authorized(reference: str, authorization: str) -> bool:
        """Confronta authorization con la firma HMAC del riferimento confermato.

        Restituisce True se la chiave temporanea della sessione è presente
        e la firma coincide. Una risposta del modello non genera questa firma.
        """
        expected = hmac.digest(confirm_key.encode(), reference.encode(), "sha256").hex()
        return bool(confirm_key) and secrets.compare_digest(
            authorization.encode(), expected.encode()
        )

    @mcp_server.tool(annotations=read_only)
    def get_profile() -> Result:
        """Fornisce nome e conto mascherato del cliente corrente."""
        # Ingresso: nessun parametro; usa il cliente fissato in build_server().
        # Uscita: Result con nome e oggetto Profile per il saluto, oppure ok=False
        # se conto o database non sono disponibili. Non modifica dati.
        try:
            profile = banking.profile()
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        return Result(ok=True, message=profile.name, profile=profile)

    @mcp_server.tool(annotations=read_only)
    def get_balance() -> Result:
        """Restituisce il saldo del cliente della sessione."""
        # Ingresso: nessun parametro; legge il solo conto della sessione.
        # Uscita: Result con saldo formattato nel messaggio, oppure rifiuto applicativo.
        # Non modifica il saldo e non permette di scegliere un altro cliente.
        return reply(banking.balance)

    @mcp_server.tool(annotations=read_only)
    def get_account_iban() -> Result:
        """Legge l’IBAN del proprio conto. Usalo per richieste come «Sai dirmi il mio IBAN?»."""
        # Ingresso: nessun parametro; il conto è determinato dal cliente della sessione.
        # Uscita: Result con l’IBAN completo letto dal database, oppure errore comprensibile.
        # È una lettura: nessun IBAN viene generato o inventato dal modello.
        return reply(banking.account_iban)

    @mcp_server.tool(annotations=read_only)
    def list_beneficiaries() -> Result:
        """Elenca i nomi e gli IBAN nella rubrica del cliente della sessione."""
        # Ingresso: nessun parametro; la rubrica è filtrata per il cliente corrente.
        # Uscita: Result con elenco testuale e lista beneficiaries, anche vuota.
        # Un errore SQLite produce ok=False con indicazione di aggiornare la demo.
        # Non aggiunge contatti e non mostra rubriche di altri clienti.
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

    @mcp_server.tool(annotations=read_only)
    def list_movements(
        limit: Annotated[int, Field(ge=1, le=20)] = 5, reference: Reference | None = None
    ) -> Result:
        """Mostra gli ultimi movimenti o cerca la ricevuta per riferimento esatto."""

        # Parametri:
        #     limit: massimo 1–20 movimenti, con valore predefinito 5.
        #     reference: riferimento facoltativo di una ricevuta; se presente prevale su limit.
        # Uscita: Result con elenco o ricevuta del conto. Per un ordine di azioni,
        # message contiene il testo e receipt_reference il riferimento.
        # Non registra movimenti; errori di dominio e database passano attraverso reply().
        def find_movements() -> str | TransferReceipt | StockReceipt:
            """Cerca i movimenti o una ricevuta tra le operazioni del conto corrente."""
            try:
                return banking.movements(limit, reference)
            except ReceiptUnavailable:
                # La ricerca dell'ordine usa lo stesso riferimento e lo stesso conto.
                # Altri errori del servizio bancario si propagano a reply().
                if reference and (receipt := investments.receipt(reference)) is not None:
                    return receipt
                raise

        return reply(find_movements)

    @mcp_server.tool(annotations=read_only)
    def get_atm_fees(network: Literal["own", "other"] | None = None) -> Result:
        """Consulta le commissioni per prelievi presso ATM della banca o di altre banche."""
        # Parametri:
        #     network: own per la rete della banca, other per altre banche, None per entrambe.
        # Uscita: Result con tariffe vigenti del piano del cliente e relative date.
        # Consulta le condizioni; non esegue un prelievo e non addebita commissioni.
        return reply(lambda: banking.atm_fees(network))

    @mcp_server.tool(annotations=read_only)
    def get_bank_info(topic: Literal["assistenza", "orari"]) -> Result:
        """Consulta i canali di assistenza oppure gli orari degli sportelli della banca."""
        # Parametri:
        #     topic: argomento ammesso, assistenza oppure orari.
        # Uscita: Result con informazione comune, fonte e data di aggiornamento.
        # Legge il catalogo della banca senza modificare dati.
        return reply(lambda: banking.info(topic))

    @mcp_server.tool(annotations=read_only)
    def get_exchange_rate(base: Currency = "EUR", quote: Currency = "USD") -> Result:
        """Mostra il tasso di cambio tra due valute, come da euro a dollari."""
        # Parametri:
        #     base: codice di tre lettere della valuta di partenza, EUR se omesso.
        #     quote: codice di tre lettere della valuta di arrivo, USD se omesso.
        # Uscita: Result con tasso informativo, verso, data e fonte, o dato indisponibile.
        # Non aggiorna le quotazioni e non effettua cambi sul conto.
        return reply(lambda: banking.exchange(base, quote))

    @mcp_server.tool(annotations=read_only)
    def convert_currency(amount: Amount, base: Currency, quote: Currency) -> Result:
        """Converte un importo dalla valuta base alla valuta di destinazione.
        Esempio: «Converti 100 dollari in euro»."""
        # Parametri:
        #     amount: importo decimale come testo nella valuta di partenza.
        #     base: codice di tre lettere della valuta di partenza.
        #     quote: codice di tre lettere della valuta di destinazione.
        # Uscita: Result con conversione arrotondata, tasso, data e fonte, oppure rifiuto.
        # Il servizio usa Decimal; i saldi non cambiano.
        return reply(lambda: banking.exchange(base, quote, amount))

    @mcp_server.tool(annotations=read_only)
    def list_stocks() -> Result:
        """Elenca le azioni disponibili e il prezzo di listino per azione."""
        # Il testo mostra il listino. L'elenco strutturato consente all'harness di
        # riscontrare i nomi e i simboli dei titoli nei seguiti della conversazione.
        try:
            stocks = investments.catalogue()
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        if not stocks:
            return Result(ok=True, message="Il listino non contiene azioni disponibili.", stocks=[])
        lines = ["Azioni disponibili"]
        lines.extend(stock.text() for stock in stocks)
        return Result(ok=True, message="\n".join(lines), stocks=stocks)

    @mcp_server.tool(annotations=read_only)
    def list_stock_positions() -> Result:
        """Mostra le azioni già possedute dal cliente, con quantità e valore del portafoglio."""
        # L'identità proviene dalla sessione, mentre le quantità vengono dagli
        # ordini registrati per quel conto.
        return reply(investments.portfolio)

    def prepare_stock_order(
        stock: str, mode: StockOrderMode, amount: str, *, side: StockSide = "buy"
    ) -> Result:
        """Sostituisce il riepilogo in memoria con titolo e importo o quantità indicati.

        Stock identifica il titolo. Mode e amount indicano controvalore in EUR
        o quantità, mentre side indica acquisto o vendita.
        Restituisce il riepilogo con riferimento o un rifiuto, senza contabilità.
        """
        nonlocal pending
        # Anche una nuova proposta rifiutata sostituisce il riepilogo precedente.
        pending = None
        try:
            pending = investments.preview(secrets.token_hex(16), stock, mode, amount, side=side)
        except BankError as exc:
            return Result(ok=False, message=str(exc))
        except sqlite3.Error:
            return Result(ok=False, message="Database temporaneamente non disponibile.")
        return Result(
            ok=True,
            message=pending.summary(),
            reference=pending.reference,
            stock_side=pending.side,
            stock_order=pending.details(),
        )

    @mcp_server.tool(annotations=preview_only)
    def preview_stock_budget(stock: StockName, budget_eur: Amount) -> Result:
        """Prepara un acquisto per importo, per esempio «Voglio 100€ in azioni Apple».
        Stock è il nome o simbolo dichiarato. Budget_eur è l'importo come stringa numerica."""
        # Il servizio calcola sul listino la frazione acquistabile entro il budget.
        return prepare_stock_order(stock, "budget_eur", budget_eur)

    @mcp_server.tool(annotations=preview_only)
    def preview_stock_quantity(stock: StockName, shares: WholeShares) -> Result:
        """Prepara un acquisto per quantità, per esempio «Compra 5 azioni Apple».
        Stock è il nome o simbolo dichiarato. Shares è la quantità intera da comprare."""
        # La quantità del cliente è fissa. Il servizio ricava il totale dalla quotazione.
        return prepare_stock_order(stock, "shares", str(shares))

    @mcp_server.tool(annotations=preview_only)
    def preview_stock_sale_amount(stock: StockName, value_eur: Amount) -> Result:
        """Prepara una vendita per controvalore, ad esempio «Vendi 100€ di azioni UniCredit».
        Stock è il titolo dichiarato. Value_eur è l'importo da incassare come stringa numerica."""
        # Il preventivo converte l'importo in azioni vendibili e verifica la
        # posizione del conto. L'accredito richiede il riferimento confermato.
        return prepare_stock_order(stock, "budget_eur", value_eur, side="sell")

    @mcp_server.tool(annotations=preview_only)
    def preview_stock_sale_quantity(stock: StockName, shares: WholeShares | Amount) -> Result:
        """Prepara una vendita a quantità, ad esempio «Vendi 4 azioni UniCredit».
        Stock è il titolo dichiarato. Shares è un intero o una frazione come stringa numerica."""
        # Il preventivo confronta la quantità con il posseduto, poi calcola il
        # controvalore al prezzo sintetico del titolo.
        return prepare_stock_order(stock, "shares", str(shares), side="sell")

    @mcp_server.tool(annotations=preview_only)
    def preview_transfer(
        iban: Annotated[str, Field(max_length=64)],
        beneficiary: Annotated[str, Field(max_length=80)],
        amount: Amount,
    ) -> Result:
        """Prepara un bonifico in EUR, per esempio «Fai un bonifico di 25 euro a Mario Rossi».
        Usa il nome dichiarato e, per un beneficiario fuori rubrica, l'IBAN italiano completo."""
        # Parametri:
        #     iban: destinazione italiana completa da validare.
        #     beneficiary: nome del destinatario dichiarato dal cliente.
        #     amount: importo in euro come testo, poi convertito in centesimi dal servizio.
        # Uscita: Result con riferimento, dettagli e riepilogo oppure motivo del rifiuto.
        # Sostituisce la proposta precedente in memoria, anche se la nuova richiesta
        # fallisce. Non registra bonifici: la scrittura richiede execute_transfer.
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

    @mcp_server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
        )
    )
    def execute_transfer(reference: Reference, authorization: str) -> Result:
        """Registra la proposta con l’autorizzazione della conferma esplicita."""
        # Parametri:
        #     reference: riferimento della proposta confermata o di un bonifico già registrato.
        #     authorization: firma HMAC esadecimale prodotta dall’harness dopo la conferma.
        # Uscita: Result con ricevuta e saldo oppure ok=False per un rifiuto.
        # Verifica la firma prima di consumare la proposta. Il servizio bancario esegue
        # la transazione e riconosce i riferimenti già registrati per evitare duplicati.
        # Questo tool non viene offerto al modello nel catalogo della conversazione.
        nonlocal pending
        if not authorized(reference, authorization):
            return Result(ok=False, message="Conferma non autorizzata.")
        proposal = None
        if isinstance(pending, Transfer) and pending.reference == reference:
            proposal, pending = pending, None
        return reply(lambda: banking.execute(reference, proposal))

    @mcp_server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
        )
    )
    def execute_stock_order(reference: Reference, authorization: str) -> Result:
        """Registra l'ordine del riferimento confermato con firma HMAC della sessione."""
        # La firma arriva dall'harness dopo il comando di conferma della CLI o del web.
        # La verifica precede il consumo del riepilogo. La scrittura usa quantità e
        # prezzo e verso già mostrati nel preventivo. Una ripetizione può leggere la ricevuta.
        nonlocal pending
        if not authorized(reference, authorization):
            return Result(ok=False, message="Conferma non autorizzata.")
        proposal = None
        if isinstance(pending, StockOrder) and pending.reference == reference:
            proposal, pending = pending, None
        return reply(lambda: investments.execute(reference, proposal))

    return mcp_server


def main() -> None:
    """Avvia il processo MCP locale lasciando lo stdout al protocollo.

    Non riceve parametri Python: legge --db e --customer dalla riga di comando
    e la chiave di conferma dalla variabile indicata da SECRET_ENV.
    Avvia il server su stdio e resta in esecuzione finché il trasporto è aperto.
    Non restituisce dati applicativi su stdout, riservato ai messaggi MCP.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--customer", required=True)
    args = parser.parse_args()
    build_server(args.db, args.customer, os.environ.get(SECRET_ENV, "")).run(transport="stdio")


if __name__ == "__main__":
    main()
