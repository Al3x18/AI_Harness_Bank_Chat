"""Genera un database sintetico ripetibile per la demo."""

import argparse
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from faker import Faker

from bank_chat.backend.database.sqlite import DEFAULT_DB, connect

# ABI e CAB a zero e cifre di controllo valide, come per la rubrica demo.
DEMO_ACCOUNT_IBANS = {
    "AC001": "IT56A0000000000000000000001",
    "AC002": "IT29A0000000000000000000002",
}
DEMO_CONTACTS = {
    "CL001": ("Francesco Rossi", "Giulia Bianchi", "Studio Verdi"),
    "CL002": ("Elena Moretti", "Luca Ferri", "Marina Riva"),
}
DEMO_MOVEMENTS = {
    "AC001": ("Bonifico da Studio Aurora · Rimborso spese", "Pagamento carta · Nike"),
    "AC002": ("Bonifico da Elena Moretti · Rimborso cena", "Pagamento carta · Coop"),
}
DEMO_EUR_RATES = {"GBP": "0.86", "CHF": "0.94", "CAD": "1.50"}
DEMO_STOCKS = [("AAPL", "Apple", 19_000), ("UCG", "UniCredit", 4_000), ("NVDA", "NVIDIA", 12_500)]
DEMO_INITIAL_BALANCES = {"CL001": 125_000, "CL002": 500_000}
DEMO_BASE_CARD_PAYMENT_CENTS = 5_000
DEMO_PLUS_CARD_PAYMENT_CENTS = 800


def prepare_investments(connection: sqlite3.Connection) -> None:
    """Crea il catalogo sintetico e il registro ordini nella transazione del chiamante.

    Usa la connessione già aperta e la data dell'ultimo riferimento demo EUR/USD.
    Conserva catalogo e ordini esistenti. Restituisce None; gli errori SQLite
    si propagano al chiamante, che gestisce commit e rollback.
    """
    connection.execute(
        """CREATE TABLE IF NOT EXISTS stocks (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            quoted_on TEXT NOT NULL
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS stock_orders (
            reference TEXT PRIMARY KEY,
            account_id TEXT NOT NULL REFERENCES accounts(id),
            symbol TEXT NOT NULL REFERENCES stocks(symbol),
            quantity_micros INTEGER NOT NULL CHECK (quantity_micros > 0),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            total_cents INTEGER NOT NULL CHECK (total_cents > 0),
            movement_id INTEGER NOT NULL UNIQUE REFERENCES movements(id)
        )"""
    )
    quoted_on = (
        connection.execute(
            "SELECT MAX(effective_on) FROM exchange_rates WHERE base = 'EUR' AND quote = 'USD'"
        ).fetchone()[0]
        or date.today().isoformat()
    )
    connection.executemany(
        """INSERT INTO stocks VALUES (?, ?, ?, ?) ON CONFLICT (symbol) DO NOTHING""",
        [(symbol, name, price, quoted_on) for symbol, name, price in DEMO_STOCKS],
    )


def prepare_exchange_rates(connection: sqlite3.Connection) -> None:
    """Aggiunge i cambi sintetici alla data dell'ultimo riferimento demo EUR/USD.

    Usa la connessione già aperta dal chiamante e la data del seed, se presente.
    La chiave composta da coppia e data rende ripetibile l'aggiornamento.
    Restituisce None e lascia commit e rollback al chiamante. Gli errori SQLite
    si propagano al chiamante.
    """
    effective_on = (
        connection.execute(
            "SELECT MAX(effective_on) FROM exchange_rates WHERE base = 'EUR' AND quote = 'USD'"
        ).fetchone()[0]
        or date.today().isoformat()
    )
    connection.executemany(
        """INSERT INTO exchange_rates (base, quote, rate, effective_on, source)
           VALUES ('EUR', ?, ?, ?, 'Dataset sintetico')
           ON CONFLICT (base, quote, effective_on) DO NOTHING""",
        [(quote, rate, effective_on) for quote, rate in DEMO_EUR_RATES.items()],
    )


def prepare_beneficiaries(connection: sqlite3.Connection) -> None:
    """Crea la rubrica e associa a ciascun cliente demo IBAN sintetici distinti.

    Parametri:
        connection: connessione di scrittura al database che contiene i clienti demo.
    Effetti:
        Crea la tabella rubrica se assente e aggiunge i contatti sintetici dei clienti
        previsti. Non duplica gli IBAN già presenti e non esegue commit autonomi.
        Restituisce None; gli errori SQLite si propagano al chiamante.
    """
    connection.execute(Path(__file__).with_name("beneficiaries.sql").read_text(encoding="utf-8"))
    for customer, names in DEMO_CONTACTS.items():
        for index, name in enumerate(names, start=1):
            # ABI e CAB valgono zero. Il codice resta dimostrativo anche se il checksum è valido.
            bban = f"A0000000000{int(customer[2:]):04d}{index:08d}"
            check = 98 - int(f"10{bban[1:]}182900") % 97
            connection.execute(
                """INSERT INTO beneficiaries (customer_id, name, iban)
                   SELECT id, ?, ? FROM customers WHERE id = ?
                   ON CONFLICT (customer_id, iban) DO NOTHING""",
                (name, f"IT{check:02d}{bban}", customer),
            )


def upgrade_database(path: Path) -> None:
    """Aggiorna una demo esistente in una transazione, conservando saldi e movimenti.

    Parametri:
        path: percorso di una demo già esistente, da aggiornare senza reinizializzarla.
    Effetti:
        Aggiunge IBAN, rubrica, cambi e catalogo azioni mancanti e aggiorna le vecchie causali.
        Conserva saldi e operazioni registrate; la transazione annulla le modifiche
        in caso di errore. Restituisce None; può essere richiamata più volte.
    """
    with connect(path, write=True) as connection:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
        if "iban" not in columns:
            connection.execute(
                "ALTER TABLE accounts ADD COLUMN iban TEXT CHECK (length(iban) = 27)"
            )
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS accounts_by_iban ON accounts(iban)")
        connection.executemany(
            "UPDATE accounts SET iban = ? WHERE id = ? AND iban IS NULL",
            [(iban, account) for account, iban in DEMO_ACCOUNT_IBANS.items()],
        )
        prepare_beneficiaries(connection)
        prepare_exchange_rates(connection)
        prepare_investments(connection)
        for account, (credit, debit) in DEMO_MOVEMENTS.items():
            connection.executemany(
                """UPDATE movements SET description = ? WHERE account_id = ?
                   AND transfer_reference IS NULL AND description = ?""",
                [(credit, account, "Saldo iniziale demo"), (debit, account, "Acquisto simulato")],
            )
        connection.execute(
            """UPDATE movements AS m
               SET description = 'Bonifico a ' || t.beneficiary
               FROM transfers AS t
               WHERE m.transfer_reference = t.reference AND m.account_id = t.account_id
                 AND m.description = 'Bonifico simulato'"""
        )


def seed_database(path: Path, today: date | None = None) -> None:
    """Popola un file temporaneo e pubblica il dataset senza sovrascritture.

    Parametri:
        path: destinazione del nuovo database; le cartelle mancanti vengono create.
        today: data base per movimenti e tariffe; None usa la data locale corrente.
    Effetti:
        Genera nomi ripetibili con Faker e popola un file temporaneo. Pubblica il file
        completo senza sovrascrivere una destinazione creata anche nel frattempo.
        Restituisce None. FileExistsError segnala un database già presente;
        gli altri errori di filesystem o SQLite si propagano al chiamante.
    """
    today = today or date.today()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Il database esiste già: {path}")
    faker = Faker("it_IT")
    faker.seed_instance(26)

    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / "seed.sqlite3"
        with closing(sqlite3.connect(staged)) as connection:
            connection.executescript(Path(__file__).with_name("schema.sql").read_text())
            with connection:
                populate(connection, faker, today)
        # Il collegamento atomico fallisce se un altro seed ha già creato il file.
        path.hardlink_to(staged)


def populate(connection: sqlite3.Connection, faker: Faker, today: date) -> None:
    """Inserisce due conti, le condizioni della banca e riferimenti di cambio datati.

    Parametri:
        connection: connessione al database con schema già creato, nella transazione del seed.
        faker: generatore inizializzato con un seme, usato per i nomi sintetici.
        today: data di riferimento per cambi, tariffe e movimenti iniziali.
    Effetti:
        Inserisce clienti, conti, rubriche, tariffe, informazioni, cambi e movimenti.
        I due saldi diversi permettono prove con fondi sufficienti e insufficienti.
        Restituisce None e lascia commit o rollback al chiamante.
    """
    start = (today - timedelta(days=30)).isoformat()
    connection.executemany(
        "INSERT INTO customers VALUES (?, ?)",
        [("CL001", faker.name_female()), ("CL002", faker.name_male())],
    )
    prepare_beneficiaries(connection)
    connection.executemany(
        "INSERT INTO fee_plans VALUES (?, ?)", [("BASE", "Conto Base"), ("PLUS", "Conto Plus")]
    )
    connection.executemany(
        "INSERT INTO accounts (id, customer_id, plan_id, currency, balance_cents, iban) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                "AC001",
                "CL001",
                "BASE",
                "EUR",
                DEMO_INITIAL_BALANCES["CL001"],
                DEMO_ACCOUNT_IBANS["AC001"],
            ),
            (
                "AC002",
                "CL002",
                "PLUS",
                "EUR",
                DEMO_INITIAL_BALANCES["CL002"],
                DEMO_ACCOUNT_IBANS["AC002"],
            ),
        ],
    )
    connection.executemany(
        "INSERT INTO fees VALUES (?, ?, ?, ?, NULL, ?)",
        [
            ("BASE", "atm", "own", start, 0),
            ("BASE", "atm", "other", start, 150),
            ("BASE", "transfer", "online", start, 100),
            ("PLUS", "atm", "own", start, 0),
            ("PLUS", "atm", "other", start, 50),
            ("PLUS", "transfer", "online", start, 0),
        ],
    )
    connection.executemany(
        "INSERT INTO bank_info VALUES (?, ?, ?, ?)",
        [
            (
                "assistenza",
                "Chat e messaggi dall’area riservata, lun–ven 08:00–18:00.",
                start,
                "Catalogo Banca Demo",
            ),
            (
                "orari",
                "Lo sportello dimostrativo è aperto lun–ven 09:00–13:00.",
                start,
                "Catalogo Banca Demo",
            ),
        ],
    )
    connection.executemany(
        "INSERT INTO exchange_rates VALUES (?, ?, ?, ?, ?)",
        [
            ("EUR", "USD", "1.08", start, "Dataset sintetico"),
            ("EUR", "USD", "1.10", today.isoformat(), "Dataset sintetico"),
        ],
    )
    prepare_exchange_rates(connection)
    prepare_investments(connection)
    connection.executemany(
        """INSERT INTO movements (account_id, booked_at, description, amount_cents)
           VALUES (?, ?, ?, ?)""",
        [
            (
                "AC001",
                f"{start}T08:00:00+00:00",
                DEMO_MOVEMENTS["AC001"][0],
                DEMO_INITIAL_BALANCES["CL001"] + DEMO_BASE_CARD_PAYMENT_CENTS,
            ),
            (
                "AC001",
                f"{today}T08:00:00+00:00",
                DEMO_MOVEMENTS["AC001"][1],
                -DEMO_BASE_CARD_PAYMENT_CENTS,
            ),
            (
                "AC002",
                f"{start}T08:00:00+00:00",
                DEMO_MOVEMENTS["AC002"][0],
                DEMO_INITIAL_BALANCES["CL002"] + DEMO_PLUS_CARD_PAYMENT_CENTS,
            ),
            (
                "AC002",
                f"{today}T08:00:00+00:00",
                DEMO_MOVEMENTS["AC002"][1],
                -DEMO_PLUS_CARD_PAYMENT_CENTS,
            ),
        ],
    )


def main() -> None:
    """Esegue il popolamento da riga di comando.

    Non riceve parametri Python: legge --db e --upgrade dalla riga di comando.
    Crea il dataset oppure aggiorna quello esistente e stampa il percorso finale.
    Restituisce None in caso di successo; termina con codice 1 per gli errori
    previsti di filesystem o database, senza sovrascrivere il dataset esistente.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument(
        "--upgrade", action="store_true", help="Aggiorna il database demo esistente."
    )
    args = parser.parse_args()
    try:
        if args.upgrade:
            upgrade_database(args.db)
        else:
            seed_database(args.db)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Database sintetico pronto: {args.db}")


if __name__ == "__main__":
    main()
