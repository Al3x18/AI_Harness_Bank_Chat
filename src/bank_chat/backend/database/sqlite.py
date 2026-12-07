"""Connessione SQLite e confini delle transazioni."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

DEFAULT_DB = Path("data/runtime/bank.sqlite3")
StockSide = Literal["buy", "sell"]


@contextmanager
def connect(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Apre il database esistente e chiude la connessione anche dopo un errore.

    Parametri:
        path: database esistente; non viene creato implicitamente se manca.
        write: False apre in sola lettura; True avvia una transazione BEGIN IMMEDIATE.
    Fornisce:
        Nel blocco with, una connessione con righe accessibili per nome di colonna.
    Effetti:
        Abilita le chiavi esterne; al termine conferma la transazione oppure esegue
        rollback in caso di errore, poi chiude sempre la connessione.
        La scrittura riservata prima della lettura evita controlli su saldi concorrenti.
        Gli errori SQLite si propagano al chiamante.
    """
    mode = "rw" if write else "ro"
    uri = f"{path.resolve().as_uri()}?mode={mode}"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            # Riserva la scrittura prima di leggere saldo e ricevuta.
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection


def own_account(connection: sqlite3.Connection, customer_id: str) -> sqlite3.Row | None:
    """Cerca il solo conto associato al cliente della sessione.

    Parametri:
        connection: connessione SQLite già aperta dal chiamante.
        customer_id: proprietario della sessione, usato come filtro della query.
    Restituisce:
        Riga del conto con nomi di cliente e piano tariffario, oppure None se assente.
        Non apre altre connessioni e non modifica dati.
    """
    return connection.execute(
        """SELECT accounts.*, fee_plans.name AS plan_name, customers.name AS customer_name
           FROM accounts JOIN fee_plans ON fee_plans.id = accounts.plan_id
           JOIN customers ON customers.id = accounts.customer_id
           WHERE customer_id = ?""",
        (customer_id,),
    ).fetchone()


def account_plan_id(connection: sqlite3.Connection, customer_id: str) -> str | None:
    """Legge l'identificativo del piano associato a un profilo demo.

    Usa il codice cliente sulla connessione in lettura del chiamante.
    Restituisce il piano o None se manca il conto. La query legge solo il piano.
    """
    row = connection.execute(
        "SELECT plan_id FROM accounts WHERE customer_id = ?", (customer_id,)
    ).fetchone()
    return row["plan_id"] if row is not None else None


def beneficiaries(connection: sqlite3.Connection, customer_id: str) -> list[sqlite3.Row]:
    """Legge soltanto i beneficiari salvati dal cliente della sessione.

    Parametri:
        connection: connessione aperta per la lettura.
        customer_id: cliente cui appartengono i contatti da mostrare.
    Restituisce:
        Lista di righe con nome e IBAN, ordinata per nome e poi IBAN; può essere vuota.
        La query non restituisce contatti appartenenti ad altri clienti.
    """
    return connection.execute(
        """SELECT name, iban FROM beneficiaries WHERE customer_id = ?
           ORDER BY name COLLATE NOCASE, iban""",
        (customer_id,),
    ).fetchall()


def active_fees(
    connection: sqlite3.Connection, plan_id: str, operation: str, today: str
) -> list[sqlite3.Row]:
    """Carica le tariffe valide, dalla più recente per ciascuna rete.

    Parametri:
        connection: connessione già aperta.
        plan_id: piano tariffario del conto.
        operation: operazione da filtrare, atm oppure transfer.
        today: data di riferimento nel formato ISO AAAA-MM-GG.
    Restituisce:
        Tutte le tariffe valide in quella data, ordinate per rete e data decrescente.
        Il servizio bancario sceglie la prima tariffa di ciascuna rete; lista vuota
        se non esistono condizioni applicabili. Non modifica il database.
    """
    return connection.execute(
        """SELECT network, amount_cents, valid_from, valid_until FROM fees
           WHERE plan_id = ? AND operation = ? AND valid_from <= ?
             AND (valid_until IS NULL OR valid_until >= ?)
           ORDER BY network, valid_from DESC""",
        (plan_id, operation, today, today),
    ).fetchall()


def recent_movements(
    connection: sqlite3.Connection, account_id: str, limit: int
) -> list[sqlite3.Row]:
    """Restituisce i movimenti del conto in ordine cronologico inverso.

    Parametri:
        connection: connessione già aperta.
        account_id: conto autorizzato risolto dal servizio bancario.
        limit: numero massimo di righe da restituire, già validato dal tool MCP.
    Restituisce:
        Lista con data, descrizione e importo in centesimi, dalla data più recente;
        l’id ordina i movimenti a parità di data. Può restituire meno righe del limite.
    """
    return connection.execute(
        """SELECT booked_at, description, amount_cents FROM movements
           WHERE account_id = ? ORDER BY booked_at DESC, id DESC LIMIT ?""",
        (account_id, limit),
    ).fetchall()


def bank_info(connection: sqlite3.Connection, topic: str) -> sqlite3.Row | None:
    """Legge una voce del catalogo della banca.

    Parametri:
        connection: connessione già aperta.
        topic: chiave dell’informazione comune, per esempio assistenza.
    Restituisce:
        Riga con risposta, fonte e aggiornamento, oppure None per un argomento assente.
        È una lettura del catalogo, indipendente dal cliente.
    """
    return connection.execute("SELECT * FROM bank_info WHERE topic = ?", (topic,)).fetchone()


def latest_rate(
    connection: sqlite3.Connection, base: str, quote: str, today: str
) -> sqlite3.Row | None:
    """Carica il riferimento più recente per una coppia, anche nel verso opposto.

    Parametri:
        connection: connessione già aperta.
        base: codice valuta di partenza, normalizzato dal chiamante.
        quote: codice valuta di destinazione, normalizzato dal chiamante.
        today: data limite ISO AAAA-MM-GG per escludere quotazioni future.
    Restituisce:
        Riga del tasso più recente per la coppia diretta o inversa, oppure None.
        A parità di data preferisce il verso richiesto. Il tasso resta nel verso
        memorizzato: l’eventuale inversione compete al servizio bancario.
    """
    return connection.execute(
        """SELECT * FROM exchange_rates
           WHERE ((base = ? AND quote = ?) OR (base = ? AND quote = ?))
             AND effective_on <= ?
           ORDER BY effective_on DESC, (base = ?) DESC LIMIT 1""",
        (base, quote, quote, base, today, base),
    ).fetchone()


def receipt(connection: sqlite3.Connection, account_id: str, reference: str) -> sqlite3.Row | None:
    """Legge la ricevuta e il saldo disponibile del conto che ha disposto il bonifico.

    Parametri:
        connection: connessione aperta, anche nella transazione appena contabilizzata.
        account_id: conto autorizzato dal servizio bancario.
        reference: identificativo univoco del bonifico da recuperare.
    Restituisce:
        Riga con bonifico e saldo attuale del conto, solo se esiste il relativo movimento;
        None se la ricevuta non è disponibile per quel conto.
        Il saldo è quello della lettura, non un saldo storico conservato nel bonifico.
    """
    return connection.execute(
        """SELECT transfers.*, accounts.balance_cents FROM transfers
           JOIN accounts ON accounts.id = transfers.account_id
           JOIN movements
           ON movements.transfer_reference = transfers.reference
             AND movements.account_id = transfers.account_id
           WHERE transfers.account_id = ? AND transfers.reference = ?""",
        (account_id, reference),
    ).fetchone()


def debit(connection: sqlite3.Connection, account_id: str, total_cents: int) -> bool:
    """Addebita il totale sul conto autorizzato se il saldo è sufficiente.

    Usa la connessione e la transazione di scrittura del chiamante, il conto già
    verificato e un totale positivo in centesimi. Restituisce True se il saldo
    è stato aggiornato. Il vincolo sul saldo fa parte dello stesso UPDATE
    che registra l'addebito. Gli errori si propagano al chiamante.
    """
    return bool(
        connection.execute(
            """UPDATE accounts SET balance_cents = balance_cents - ?
               WHERE id = ? AND balance_cents >= ?""",
            (total_cents, account_id, total_cents),
        ).rowcount
    )


def book_transfer(
    connection: sqlite3.Connection,
    account_id: str,
    reference: str,
    beneficiary: str,
    iban: str,
    amount_cents: int,
    fee_cents: int,
    booked_at: str,
) -> bool:
    """Registra addebito, bonifico e movimento nella transazione del chiamante.

    Parametri:
        connection: connessione nella transazione di scrittura gestita dal chiamante.
        account_id: conto da addebitare, già verificato come appartenente al cliente.
        reference: riferimento univoco che impedisce una doppia registrazione.
        beneficiary: nome confermato del destinatario.
        iban: IBAN confermato e già validato.
        amount_cents: importo positivo del bonifico in centesimi.
        fee_cents: commissione in centesimi da aggiungere all’importo.
        booked_at: data e ora ISO da conservare nel bonifico e nel movimento.
    Restituisce:
        True dopo le tre scritture; False se non è possibile addebitare il totale.
    Effetti:
        Aggiorna il saldo e inserisce bonifico e movimento. Non esegue commit:
        il chiamante deve gestire atomicità e rollback per gli errori SQLite.
    """
    total = amount_cents + fee_cents
    if not debit(connection, account_id, total):
        return False
    connection.execute(
        """INSERT INTO transfers
           (reference, account_id, beneficiary, iban, amount_cents, fee_cents, booked_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (reference, account_id, beneficiary, iban, amount_cents, fee_cents, booked_at),
    )
    connection.execute(
        """INSERT INTO movements (account_id, transfer_reference, booked_at, description,
                                  amount_cents)
           VALUES (?, ?, ?, ?, ?)""",
        (account_id, reference, booked_at, f"Bonifico a {beneficiary}", -total),
    )
    return True


def stock_catalog_exists(connection: sqlite3.Connection) -> bool:
    """Verifica se la connessione punta a una demo con il registro degli acquisti.

    Restituisce True se la tabella degli ordini è presente. Non modifica il database.
    """
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'stock_orders'"
        ).fetchone()
        is not None
    )


def stocks(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """Legge tutte le quotazioni del catalogo demo dalla connessione già aperta.

    Restituisce le righe ordinate per nome. Non accede a dati dei clienti.
    """
    return connection.execute("SELECT * FROM stocks ORDER BY name COLLATE NOCASE").fetchall()


def stock(connection: sqlite3.Connection, identifier: str) -> sqlite3.Row | None:
    """Cerca un titolo per nome o simbolo senza distinzione di maiuscole.

    Usa la connessione del chiamante e restituisce la quotazione o None.
    """
    return connection.execute(
        "SELECT * FROM stocks WHERE symbol = ? COLLATE NOCASE OR name = ? COLLATE NOCASE",
        (identifier, identifier),
    ).fetchone()


def stock_receipt(
    connection: sqlite3.Connection, account_id: str, reference: str
) -> sqlite3.Row | None:
    """Legge l'ordine per riferimento e il saldo del conto autorizzato.

    Usa la connessione del chiamante. Restituisce l'ordine del solo conto
    indicato con nome, saldo e segno del movimento, oppure None.
    """
    return connection.execute(
        """SELECT o.*, s.name, a.balance_cents, m.amount_cents FROM stock_orders AS o
           JOIN stocks AS s ON s.symbol = o.symbol
           JOIN accounts AS a ON a.id = o.account_id
           JOIN movements AS m ON m.id = o.movement_id AND m.account_id = o.account_id
           WHERE o.account_id = ? AND o.reference = ?""",
        (account_id, reference),
    ).fetchone()


def stock_positions(
    connection: sqlite3.Connection, account_id: str, symbol: str | None = None
) -> list[sqlite3.Row]:
    """Ricava le posizioni del conto da ordini e movimenti registrati.

    Usa la connessione del chiamante e il conto già autorizzato. Symbol limita
    la lettura a un titolo; None legge l'intero portafoglio. Restituisce le
    posizioni positive in milionesimi di azione con le quotazioni del listino.
    """
    # Il segno del movimento distingue acquisti e vendite anche per gli ordini
    # già registrati. I preventivi in memoria non entrano nella somma.
    return connection.execute(
        """SELECT s.symbol, s.name, s.price_cents,
                  SUM(CASE WHEN m.amount_cents < 0 THEN o.quantity_micros
                           ELSE -o.quantity_micros END) AS owned_micros
           FROM stock_orders AS o
           JOIN stocks AS s ON s.symbol = o.symbol
           JOIN movements AS m ON m.id = o.movement_id AND m.account_id = o.account_id
           WHERE o.account_id = ? AND (? IS NULL OR o.symbol = ?)
           GROUP BY s.symbol
           HAVING owned_micros > 0
           ORDER BY s.name COLLATE NOCASE""",
        (account_id, symbol, symbol),
    ).fetchall()


def book_stock_order(
    connection: sqlite3.Connection,
    account_id: str,
    reference: str,
    symbol: str,
    quantity_micros: int,
    price_cents: int,
    total_cents: int,
    booked_at: str,
    *,
    side: StockSide = "buy",
) -> bool:
    """Registra ordine, movimento e variazione di saldo nella transazione del chiamante.

    Riceve conto e riferimento verificati, simbolo, quantità positiva in
    milionesimi, prezzo e totale in centesimi, orario ISO e verso dell'ordine.
    Restituisce False per fondi o titoli insufficienti, True dopo le tre
    scritture. Gli errori si propagano al chiamante, che esegue il rollback.
    """
    if side == "sell":
        # La posizione è riletta con la scrittura riservata. Due conferme
        # concorrenti non possono vendere la stessa quantità.
        positions = stock_positions(connection, account_id, symbol)
        if not positions or positions[0]["owned_micros"] < quantity_micros:
            return False
        connection.execute(
            "UPDATE accounts SET balance_cents = balance_cents + ? WHERE id = ?",
            (total_cents, account_id),
        )
        movement_cents, label = total_cents, "Vendita"
    else:
        if not debit(connection, account_id, total_cents):
            return False
        movement_cents, label = -total_cents, "Acquisto"
    # Il registro collega l'ordine al movimento appena scritto. Entrambi fanno
    # parte della stessa transazione del saldo e vengono annullati insieme.
    movement = connection.execute(
        """INSERT INTO movements (account_id, booked_at, description, amount_cents)
           VALUES (?, ?, ?, ?)""",
        (account_id, booked_at, f"{label} azioni · {symbol}", movement_cents),
    )
    connection.execute(
        """INSERT INTO stock_orders
           (reference, account_id, symbol, quantity_micros, price_cents, total_cents, movement_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            reference,
            account_id,
            symbol,
            quantity_micros,
            price_cents,
            total_cents,
            movement.lastrowid,
        ),
    )
    return True
