"""Regole della banca dimostrativa, applicate dal server MCP."""

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from pydantic import BaseModel

from bank_chat.backend.database import sqlite

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("999999999.99")
ATM_NETWORKS = {"own": "ATM della banca", "other": "ATM di altre banche in Italia"}


class Profile(BaseModel):
    """Nome e conto mascherato per le interfacce della demo."""

    name: str
    account: str
    plan: str


class Beneficiary(BaseModel):
    """Contatto della rubrica bancaria del cliente."""

    name: str
    iban: str


class TransferDetails(BaseModel):
    """Campi del riepilogo che il cliente può confermare."""

    account: str
    beneficiary: str
    iban: str
    amount_cents: int
    fee_cents: int
    total_cents: int
    expires_at: datetime


class TransferReceipt(BaseModel):
    """Dati del bonifico registrato e saldo disponibile al momento della lettura."""

    reference: str
    account: str
    beneficiary: str
    masked_iban: str
    amount_cents: int
    fee_cents: int
    total_cents: int
    balance_cents: int

    def text(self) -> str:
        """Mantiene la ricevuta leggibile anche dalla CLI.

        Non riceve parametri: legge i campi della ricevuta nell’istanza.
        Restituisce una stringa con riferimento, destinatario, costi e saldo disponibile
        alla lettura della ricevuta. Non consulta il DB e non ricalcola il saldo.
        """
        return (
            f"Bonifico simulato registrato. Riferimento: {self.reference}\n"
            f"Beneficiario: {self.beneficiary} | IBAN: {self.masked_iban}\n"
            f"Importo: {money(self.amount_cents)} | Commissione: {money(self.fee_cents)}\n"
            f"Addebito totale: {money(self.total_cents)}\n"
            f"Saldo disponibile: {money(self.balance_cents)}"
        )


class BankError(ValueError):
    """Errore di dominio con un messaggio destinato al cliente."""


class RateUnavailable(BankError):
    """La coppia richiesta è valida ma nel dataset manca una quotazione."""


class ReceiptUnavailable(BankError):
    """Il conto corrente non ha una ricevuta di bonifico per il riferimento."""


def decimal_amount(value: str) -> Decimal:
    """Converte un importo esplicito con al massimo due cifre decimali.

    Parametri:
        value: importo positivo come testo, con punto o virgola e al massimo due decimali.
    Restituisce:
        Decimal esatto, senza gli errori di rappresentazione dei numeri float.
    Errori:
        BankError per formato errato, importo nullo o negativo, o valore oltre MAX_AMOUNT.
    """
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?", value):
        raise BankError("Indica un importo positivo con al massimo due decimali.")
    amount = Decimal(value.replace(",", "."))
    if not 0 < amount <= MAX_AMOUNT:
        raise BankError("L’importo deve essere positivo.")
    return amount


def normalize_iban(value: str) -> str:
    """Compatta l’IBAN per il confronto tra domanda e proposta.

    Parametri:
        value: IBAN digitato, eventualmente con spazi e lettere minuscole.
    Restituisce:
        Stringa senza spazi e in maiuscolo. Non verifica lunghezza o cifre di controllo;
        per la validazione completa va usata valid_iban().
    """
    return "".join(value.split()).upper()


def valid_iban(value: str) -> str:
    """Valida la forma dell’IBAN italiano e il suo controllo MOD 97.

    Parametri:
        value: IBAN da normalizzare e verificare prima di preparare un bonifico.
    Restituisce:
        IBAN italiano normalizzato di 27 caratteri con controllo MOD 97 valido.
    Errori:
        BankError se forma o cifre di controllo non sono valide. Il controllo non
        dimostra che il conto esista o appartenga al beneficiario dichiarato.
    """
    iban = normalize_iban(value)
    if not re.fullmatch(r"IT[0-9]{2}[A-Z][0-9]{10}[A-Z0-9]{12}", iban):
        raise BankError("Indica un IBAN italiano completo di 27 caratteri.")
    rearranged = iban[4:] + iban[:4]
    digits = "".join(char if char.isdigit() else str(ord(char) - 55) for char in rearranged)
    if int(digits) % 97 != 1:
        raise BankError("Il controllo dell’IBAN non è valido. Verifica i caratteri.")
    return iban


def money(cents: int, currency: str = "EUR") -> str:
    """Formatta i centesimi con la virgola decimale.

    Parametri:
        cents: importo in centesimi interi, anche negativo per i movimenti in uscita.
        currency: codice della valuta da mostrare; EUR se non specificato.
    Restituisce:
        Testo con due decimali e valuta, per esempio «50,00 EUR».
        Non effettua conversioni tra valute.
    """
    return f"{Decimal(cents) / 100:.2f}".replace(".", ",") + f" {currency}"


@dataclass(frozen=True)
class Transfer:
    """Riepilogo immutabile tenuto dal server fino alla decisione."""

    reference: str
    account_id: str
    beneficiary: str
    iban: str
    amount_cents: int
    fee_cents: int
    expires_at: datetime

    def details(self) -> TransferDetails:
        """Espone alla UI i valori conservati nella proposta.

        Non riceve parametri: usa i dati immutabili della proposta nell’istanza.
        Restituisce TransferDetails con conto mascherato, IBAN, importo, commissione,
        totale e scadenza. Serve al riepilogo dell’interfaccia; non scrive nel DB.
        """
        return TransferDetails(
            account=f"•••{self.account_id[-3:]}",
            beneficiary=self.beneficiary,
            iban=self.iban,
            amount_cents=self.amount_cents,
            fee_cents=self.fee_cents,
            total_cents=self.amount_cents + self.fee_cents,
            expires_at=self.expires_at,
        )

    def summary(self) -> str:
        """Mostra al cliente esattamente i valori che verranno usati.

        Non riceve parametri: usa gli stessi dati della proposta mostrata dalla UI.
        Restituisce il riepilogo testuale per la CLI, con importo e commissione sommati.
        Non registra l’operazione e non costituisce una conferma del cliente.
        """
        return (
            f"Bonifico simulato da conto •••{self.account_id[-3:]}\n"
            f"Beneficiario: {self.beneficiary}\n"
            f"IBAN: {self.iban}\n"
            f"Importo: {money(self.amount_cents)}\n"
            f"Commissione: {money(self.fee_cents)}\n"
            f"Totale: {money(self.amount_cents + self.fee_cents)}"
        )


class Banking:
    """Esegue le operazioni sul conto del profilo associato al server MCP."""

    def __init__(self, path: Path, customer_id: str) -> None:
        """Fissa il cliente per la durata della sessione locale.

        Parametri:
            path: percorso del database SQLite su cui operare.
            customer_id: cliente fissato all’avvio del processo MCP; limita l’accesso al suo conto.
        Effetti:
            Memorizza il contesto senza aprire connessioni o restituire valori.
        """
        self.path = path
        self.customer_id = customer_id

    def account(self, connection: sqlite3.Connection) -> sqlite3.Row:
        """Usa il cliente della sessione per tutte le operazioni sul conto.

        Parametri:
            connection: connessione già aperta, eventualmente nella transazione di scrittura.
        Restituisce:
            Riga SQLite con conto, nome del cliente e piano tariffario di self.customer_id.
        Errori:
            BankError se il cliente della sessione non ha un conto disponibile.
            Riusa la connessione ricevuta per mantenere la stessa transazione del chiamante.
        """
        account = sqlite.own_account(connection, self.customer_id)
        if account is None:
            raise BankError("Conto demo non disponibile per questo profilo.")
        return account

    def balance(self) -> str:
        """Presenta il saldo disponibile.

        Non riceve parametri: legge il conto di self.customer_id nel DB self.path.
        Restituisce una stringa con saldo disponibile, valuta e conto mascherato.
        È una lettura; BankError segnala un conto assente e gli errori SQLite si propagano.
        """
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            return (
                f"Saldo disponibile sul conto •••{account['id'][-3:]}: "
                f"{money(account['balance_cents'], account['currency'])}."
            )

    def profile(self) -> Profile:
        """Recupera nome e conto associati al cliente della sessione.

        Non riceve parametri: usa il cliente fissato nell’istanza.
        Restituisce Profile con nome, conto mascherato e piano tariffario per il saluto.
        Legge il database senza modificarlo; BankError segnala un conto non disponibile.
        """
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            return Profile(
                name=account["customer_name"],
                account=f"•••{account['id'][-3:]}",
                plan=account["plan_name"],
            )

    def account_iban(self) -> str:
        """Mostra l’IBAN conservato per il conto della sessione.

        Non riceve parametri: legge l’IBAN del conto del cliente della sessione.
        Restituisce il testo con IBAN completo e riferimento mascherato del conto.
        Solleva BankError se manca il conto o se il database non contiene l’IBAN.
        Il valore proviene dal DB e non viene ricostruito dal modello.
        """
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            if "iban" not in account.keys() or not account["iban"]:
                raise BankError(
                    "IBAN non disponibile. Aggiorna il database con bank-chat-seed --upgrade."
                )
            return f"IBAN del conto •••{account['id'][-3:]}: {account['iban']}"

    def beneficiaries(self) -> list[Beneficiary]:
        """Restituisce i contatti del solo cliente associato al processo MCP.

        Non riceve parametri: filtra la tabella beneficiaries per self.customer_id.
        Restituisce una lista di Beneficiary con nome e IBAN, vuota se non ci sono contatti.
        Non modifica la rubrica; gli errori SQLite vengono gestiti dal server MCP.
        """
        with sqlite.connect(self.path) as connection:
            return [
                Beneficiary(name=row["name"], iban=row["iban"])
                for row in sqlite.beneficiaries(connection, self.customer_id)
            ]

    def movements(self, limit: int, reference: str | None) -> str | TransferReceipt:
        """Elenca i movimenti oppure restituisce la ricevuta del proprio conto.

        Parametri:
            limit: numero massimo di movimenti richiesti; il tool MCP lo limita a 1–20.
            reference: identificativo del bonifico da cercare; None per l’elenco recente.
        Restituisce:
            Testo con data, causale e importo dei movimenti, oppure TransferReceipt
            se è specificato reference; in quel caso limit non viene usato.
        Errori:
            BankError se il conto o la ricevuta del suo bonifico non sono disponibili.
            La ricerca è sempre limitata al conto del cliente della sessione.
        """
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            if reference:
                booked = sqlite.receipt(connection, account["id"], reference)
                if booked is None:
                    raise ReceiptUnavailable(
                        "Ricevuta non disponibile per il conto della sessione."
                    )
                return receipt_from_row(booked)
            movements = sqlite.recent_movements(connection, account["id"], limit)
        lines = [
            f"{row['booked_at'][:10]} | {row['description']} | {money(row['amount_cents'])}"
            for row in movements
        ]
        return "\n".join(lines) if lines else "Nessun movimento per il conto della sessione."

    def atm_fees(self, network: str | None) -> str:
        """Seleziona per ogni rete la tariffa più recente del piano del conto.

        Parametri:
            network: own per ATM della banca, other per altre banche, None per entrambe.
                I valori ammessi sono verificati dallo schema del tool MCP.
        Restituisce:
            Testo con le tariffe attualmente valide del piano del conto e le date di validità.
            Per ogni rete sceglie la tariffa più recente o segnala quella non disponibile.
            Legge il DB senza addebitare commissioni.
        """
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            fees = sqlite.active_fees(
                connection, account["plan_id"], "atm", datetime.now(UTC).date().isoformat()
            )
        active = {}
        for fee in fees:
            active.setdefault(fee["network"], fee)
        networks = [network] if network else list(ATM_NETWORKS)
        lines = [f"Commissioni prelievo del piano {account['plan_name']}"]
        for key in networks:
            fee = active.get(key)
            cost = (
                f"{money(fee['amount_cents'])}, dal {fee['valid_from']}"
                if fee
                else "tariffa non disponibile"
            )
            lines.append(f"{ATM_NETWORKS[key]}: {cost}")
        return "\n".join(lines)

    def info(self, topic: str) -> str:
        """Risponde usando la voce di catalogo e la sua provenienza.

        Parametri:
            topic: chiave del catalogo comune della banca, come assistenza oppure orari.
        Restituisce:
            Risposta testuale con fonte e data di aggiornamento.
        Errori:
            BankError se l’argomento non è presente. Non legge dati di altri clienti.
        """
        with sqlite.connect(self.path) as connection:
            row = sqlite.bank_info(connection, topic)
        if row is None:
            raise BankError(
                "Informazione non disponibile. Puoi chiedere come contattare l’assistenza."
            )
        return f"{row['answer']}\nFonte: {row['source']}, aggiornamento {row['updated_on']}."

    def exchange(self, base: str, quote: str, amount: str | None = None) -> str:
        """Legge il tasso e calcola la conversione con aritmetica decimale.

        Parametri:
            base: valuta di partenza, normalizzata in maiuscolo.
            quote: valuta di destinazione.
            amount: importo nella valuta base come testo; None per mostrare soltanto il tasso.
        Restituisce:
            Testo con ultimo tasso non futuro, data e fonte; se amount è presente,
            anche l’importo convertito con arrotondamento ROUND_HALF_UP a due decimali.
        Errori:
            RateUnavailable se manca il tasso, BankError se l’importo è invalido.
            Può usare il tasso inverso. Il calcolo è informativo.
        """
        base, quote = base.strip().upper(), quote.strip().upper()
        original = decimal_amount(amount) if amount is not None else None
        with sqlite.connect(self.path) as connection:
            row = sqlite.latest_rate(connection, base, quote, datetime.now(UTC).date().isoformat())
        if row is None:
            raise RateUnavailable(f"Nessun tasso demo disponibile per {base}/{quote}.")
        stored = Decimal(row["rate"])
        direct = row["base"] == base
        rate = stored if direct else Decimal(1) / stored
        display = format(rate.quantize(Decimal("0.000001")).normalize(), "f").replace(".", ",")
        result = (
            f"Ultimo riferimento disponibile: 1 {base} = {display} {quote}"
            f"{'' if direct else ' circa'}."
            f"\nData: {row['effective_on']} | Fonte: {row['source']} | Uso informativo."
        )
        if original is not None:
            # Per il verso inverso dividiamo per il tasso registrato con precisione piena.
            converted = original * stored if direct else original / stored
            converted = converted.quantize(CENT, rounding=ROUND_HALF_UP)
            result = (
                f"{money(int(original * 100), base)} ≈ "
                f"{money(int(converted * 100), quote)}.\n{result}"
            )
        return result

    def preview(self, reference: str, iban: str, beneficiary: str, amount: str) -> Transfer:
        """Valida il bonifico e restituisce un preventivo senza scritture SQLite.

        Parametri:
            reference: riferimento univoco generato dal server per la proposta.
            iban: destinazione italiana, da normalizzare e validare.
            beneficiary: nome dichiarato del destinatario, da ripulire dagli spazi ripetuti.
            amount: importo in euro come testo con al massimo due decimali.
        Restituisce:
            Transfer con importo in centesimi, tariffa vigente e scadenza tra tre minuti.
        Errori:
            BankError per dati non validi, conto o tariffa assenti, oppure fondi insufficienti.
            Legge il saldo ma non lo riserva: alla conferma deve essere controllato di nuovo.
        """
        iban = valid_iban(iban)
        beneficiary = " ".join(beneficiary.split())
        if not 2 <= len(beneficiary) <= 80 or not any(char.isalpha() for char in beneficiary):
            raise BankError("Indica il nome del beneficiario.")
        cents = int(decimal_amount(amount) * 100)
        now = datetime.now(UTC)
        with sqlite.connect(self.path) as connection:
            account = self.account(connection)
            fee = transfer_fee(connection, account["plan_id"], now)
        if cents + fee > account["balance_cents"]:
            raise BankError(
                f"Saldo insufficiente per importo e commissione ({money(cents + fee)})."
            )
        return Transfer(
            reference, account["id"], beneficiary, iban, cents, fee, now + timedelta(minutes=3)
        )

    def execute(self, reference: str, proposal: Transfer | None) -> TransferReceipt:
        """Controlla proposta e saldo entro una transazione idempotente.

        Parametri:
            reference: riferimento della disposizione confermata, usato anche contro i duplicati.
            proposal: proposta conservata dal server; può essere None nel recupero di un esito.
        Restituisce:
            TransferReceipt dell’operazione registrata, con saldo disponibile alla lettura.
        Effetti:
            Se la ricevuta esiste sul conto corrente la restituisce senza un nuovo addebito.
            Altrimenti verifica proposta, scadenza, tariffa e fondi e registra saldo,
            bonifico e movimento nella stessa transazione. Un errore provoca il rollback.
        Errori:
            BankError per controlli falliti; gli errori SQLite si propagano al server MCP.
            La verifica della firma di conferma avviene prima, nel tool execute_transfer.
        """
        with sqlite.connect(self.path, write=True) as connection:
            account = self.account(connection)
            previous = sqlite.receipt(connection, account["id"], reference)
            if previous is not None:
                return receipt_from_row(previous)
            now = datetime.now(UTC)
            if (
                not proposal
                or proposal.reference != reference
                or proposal.account_id != account["id"]
                or now >= proposal.expires_at
            ):
                raise BankError("Riepilogo non disponibile o scaduto. Prepara un nuovo bonifico.")
            if transfer_fee(connection, account["plan_id"], now) != proposal.fee_cents:
                raise BankError("La commissione è cambiata. Prepara e conferma un nuovo riepilogo.")
            if not sqlite.book_transfer(
                connection,
                account["id"],
                reference,
                proposal.beneficiary,
                proposal.iban,
                proposal.amount_cents,
                proposal.fee_cents,
                now.isoformat(timespec="seconds"),
            ):
                raise BankError("Saldo insufficiente. Non è stato registrato alcun addebito.")
            booked = sqlite.receipt(connection, account["id"], reference)
            if booked is None:
                raise BankError("Impossibile verificare il movimento. Addebito annullato.")
            # La lettura avviene nella stessa transazione dell’addebito.
            return receipt_from_row(booked)


def transfer_fee(connection: sqlite3.Connection, plan_id: str, now: datetime) -> int:
    """Legge la commissione vigente per il bonifico online.

    Parametri:
        connection: connessione del chiamante per leggere la tariffa nella stessa transazione.
        plan_id: piano tariffario associato al conto.
        now: istante di riferimento; la ricerca usa la sua data.
    Restituisce:
        Commissione intera in centesimi per un bonifico online.
    Errori:
        BankError se non è disponibile una tariffa valida per il piano.
    """
    fees = sqlite.active_fees(connection, plan_id, "transfer", now.date().isoformat())
    for fee in fees:
        if fee["network"] == "online":
            return fee["amount_cents"]
    raise BankError("Commissione del bonifico non disponibile.")


def receipt_from_row(row: sqlite3.Row) -> TransferReceipt:
    """Compone la ricevuta con i dati persistiti e l’IBAN mascherato.

    Parametri:
        row: riga ottenuta da sqlite.receipt(), con dati del bonifico e saldo corrente.
    Restituisce:
        TransferReceipt con conto e IBAN mascherati e totale comprensivo di commissione.
        Non interroga il DB: il saldo è quello già contenuto nella riga ricevuta.
    """
    return TransferReceipt(
        reference=row["reference"],
        account=f"•••{row['account_id'][-3:]}",
        beneficiary=row["beneficiary"],
        masked_iban=f"•••{row['iban'][-4:]}",
        amount_cents=row["amount_cents"],
        fee_cents=row["fee_cents"],
        total_cents=row["amount_cents"] + row["fee_cents"],
        balance_cents=row["balance_cents"],
    )
