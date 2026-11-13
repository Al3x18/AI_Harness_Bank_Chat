"""Connessione SQLite e confini delle transazioni."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

DEFAULT_DB = Path("data/runtime/bank.sqlite3")


@contextmanager
def connect(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Apre il database esistente e chiude la connessione anche dopo un errore."""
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
    """Cerca il solo conto associato al cliente della sessione."""
    return connection.execute(
        """SELECT accounts.*, fee_plans.name AS plan_name, customers.name AS customer_name
           FROM accounts JOIN fee_plans ON fee_plans.id = accounts.plan_id
           JOIN customers ON customers.id = accounts.customer_id
           WHERE customer_id = ?""",
        (customer_id,),
    ).fetchone()


def beneficiaries(connection: sqlite3.Connection, customer_id: str) -> list[sqlite3.Row]:
    """Legge soltanto i beneficiari salvati dal cliente della sessione."""
    return connection.execute(
        """SELECT name, iban FROM beneficiaries WHERE customer_id = ?
           ORDER BY name COLLATE NOCASE, iban""",
        (customer_id,),
    ).fetchall()


def active_fees(
    connection: sqlite3.Connection, plan_id: str, operation: str, today: str
) -> list[sqlite3.Row]:
    """Carica le tariffe valide, dalla più recente per ciascuna rete."""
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
    """Restituisce i movimenti del conto in ordine cronologico inverso."""
    return connection.execute(
        """SELECT booked_at, description, amount_cents FROM movements
           WHERE account_id = ? ORDER BY booked_at DESC, id DESC LIMIT ?""",
        (account_id, limit),
    ).fetchall()


def bank_info(connection: sqlite3.Connection, topic: str) -> sqlite3.Row | None:
    """Legge una voce del catalogo della banca."""
    return connection.execute("SELECT * FROM bank_info WHERE topic = ?", (topic,)).fetchone()


def latest_rate(
    connection: sqlite3.Connection, base: str, quote: str, today: str
) -> sqlite3.Row | None:
    """Carica il riferimento più recente per una coppia, anche nel verso opposto."""
    return connection.execute(
        """SELECT * FROM exchange_rates
           WHERE ((base = ? AND quote = ?) OR (base = ? AND quote = ?))
             AND effective_on <= ?
           ORDER BY effective_on DESC, (base = ?) DESC LIMIT 1""",
        (base, quote, quote, base, today, base),
    ).fetchone()


def receipt(connection: sqlite3.Connection, account_id: str, reference: str) -> sqlite3.Row | None:
    """Legge la ricevuta e il saldo disponibile del conto che ha disposto il bonifico."""
    return connection.execute(
        """SELECT transfers.*, accounts.balance_cents FROM transfers
           JOIN accounts ON accounts.id = transfers.account_id
           JOIN movements
           ON movements.transfer_reference = transfers.reference
             AND movements.account_id = transfers.account_id
           WHERE transfers.account_id = ? AND transfers.reference = ?""",
        (account_id, reference),
    ).fetchone()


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
    """Registra addebito, bonifico e movimento nella transazione del chiamante."""
    total = amount_cents + fee_cents
    changed = connection.execute(
        "UPDATE accounts SET balance_cents = balance_cents - ? WHERE id = ? AND balance_cents >= ?",
        (total, account_id, total),
    ).rowcount
    if not changed:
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
