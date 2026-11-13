"""Genera un database sintetico ripetibile per la demo."""

import argparse
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from faker import Faker

from bank_chat.backend.database.sqlite import DEFAULT_DB


def seed_database(path: Path, today: date | None = None) -> None:
    """Popola un file temporaneo e pubblica il dataset senza sovrascritture."""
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
    """Inserisce due conti, le condizioni della banca e riferimenti di cambio datati."""
    start = (today - timedelta(days=30)).isoformat()
    connection.executemany(
        "INSERT INTO customers VALUES (?, ?)",
        [("CL001", faker.name_female()), ("CL002", faker.name_male())],
    )
    connection.executemany(
        "INSERT INTO fee_plans VALUES (?, ?)", [("BASE", "Conto Base"), ("PLUS", "Conto Plus")]
    )
    connection.executemany(
        "INSERT INTO accounts VALUES (?, ?, ?, ?, ?)",
        [("AC001", "CL001", "BASE", "EUR", 125_000), ("AC002", "CL002", "PLUS", "EUR", 2200)],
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
    connection.executemany(
        """INSERT INTO movements (account_id, booked_at, description, amount_cents)
           VALUES (?, ?, ?, ?)""",
        [
            ("AC001", f"{start}T08:00:00+00:00", "Saldo iniziale demo", 130_000),
            ("AC001", f"{today}T08:00:00+00:00", "Acquisto simulato", -5000),
            ("AC002", f"{start}T08:00:00+00:00", "Saldo iniziale demo", 3000),
            ("AC002", f"{today}T08:00:00+00:00", "Acquisto simulato", -800),
        ],
    )


def main() -> None:
    """Esegue il popolamento da riga di comando."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    try:
        seed_database(args.db)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Database sintetico pronto: {args.db}")


if __name__ == "__main__":
    main()
