"""Verifica regole e atomicità sotto errori e scritture parallele."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import DEMO_IBAN

from bank_chat.backend.banking import BankError, Banking
from bank_chat.backend.database import sqlite
from bank_chat.backend.database.seed import seed_database, upgrade_database


def test_seed_preserves_existing_database(db_path: Path) -> None:
    """Il seed rifiuta una nuova inizializzazione sulla stessa destinazione.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    original = db_path.read_bytes()
    with pytest.raises(FileExistsError):
        seed_database(db_path)
    assert db_path.read_bytes() == original


@pytest.mark.use_case("UC06")
def test_writing_with_two_confirmations_books_once(db_path: Path) -> None:
    """Due scritture sullo stesso riferimento restituiscono una sola ricevuta.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    bank = Banking(db_path, "CL001")
    reference = "a" * 32
    proposal = bank.preview(reference, DEMO_IBAN, "Mario Rossi", "50")
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(bank.execute, reference, proposal)
        second = executor.submit(bank.execute, reference, proposal)
        assert first.result() == second.result()
    assert "1199,00 EUR" in bank.balance()
    with sqlite.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 1


@pytest.mark.use_case("UC06")
def test_cannot_overspend_with_distinct_confirmations(db_path: Path) -> None:
    """Una seconda proposta perde validità se il primo addebito consuma i fondi.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    bank = Banking(db_path, "CL001")
    one = bank.preview("a" * 32, DEMO_IBAN, "Mario Rossi", "700")
    two = bank.preview("b" * 32, DEMO_IBAN, "Mario Rossi", "700")
    bank.execute(one.reference, one)
    with pytest.raises(BankError, match="Saldo insufficiente"):
        bank.execute(two.reference, two)
    assert "549,00 EUR" in bank.balance()


@pytest.mark.use_case("UC06")
def test_expired_or_changed_fee_proposals_are_rejected(db_path: Path) -> None:
    """Scadenza e variazione delle commissioni richiedono un nuovo riepilogo.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    bank = Banking(db_path, "CL001")
    proposal = bank.preview("c" * 32, DEMO_IBAN, "Mario Rossi", "50")
    expired = replace(proposal, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(BankError, match="scaduto"):
        bank.execute(proposal.reference, expired)
    with sqlite.connect(db_path, write=True) as connection:
        connection.execute(
            "UPDATE fees SET amount_cents = 200 WHERE plan_id = 'BASE' AND operation = 'transfer'"
        )
    with pytest.raises(BankError, match="commissione è cambiata"):
        bank.execute(proposal.reference, proposal)
    assert "1250,00 EUR" in bank.balance()


@pytest.mark.use_case("UC06")
def test_movement_failure_rolls_back_balance_and_transfer(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un errore a metà della scrittura lascia tutte le tabelle nello stato iniziale.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
        monkeypatch: sostituzioni temporanee di pytest, ripristinate a fine prova.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    bank = Banking(db_path, "CL001")
    proposal = bank.preview("a" * 32, DEMO_IBAN, "Mario Rossi", "50")

    def interrupted(connection: sqlite3.Connection, account_id: str, *args: object) -> bool:
        """Interrompe la transazione dopo una modifica al saldo.

        Parametri:
            connection: connessione nella transazione bancaria da interrompere.
            account_id: conto di prova il cui saldo viene temporaneamente azzerato.
            args: altri parametri di book_transfer, accettati ma inutilizzati nella simulazione.
        Esito:
            Solleva sempre sqlite3.OperationalError dopo l’UPDATE; non restituisce un bool.
            Il test verifica che il rollback ripristini il saldo e impedisca inserimenti parziali.
        """
        connection.execute("UPDATE accounts SET balance_cents = 0 WHERE id = ?", (account_id,))
        raise sqlite3.OperationalError("interruzione simulata")

    monkeypatch.setattr(sqlite, "book_transfer", interrupted)
    with pytest.raises(sqlite3.OperationalError, match="simulata"):
        bank.execute(proposal.reference, proposal)
    assert "1250,00 EUR" in bank.balance()
    with sqlite.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0


def test_upgrade_adds_contacts_without_changing_balances(db_path: Path) -> None:
    """Aggiorna un database precedente e verifica che la migrazione sia ripetibile.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    bank = Banking(db_path, "CL001")
    proposal = bank.preview("f" * 32, DEMO_IBAN, "Mario Rossi", "50")
    bank.execute(proposal.reference, proposal)
    with sqlite.connect(db_path, write=True) as connection:
        connection.execute("DROP TABLE beneficiaries")
        connection.execute("DROP TABLE stock_orders")
        connection.execute("DROP TABLE stocks")
        connection.execute("DELETE FROM exchange_rates WHERE quote <> 'USD'")
        connection.execute("DROP INDEX accounts_by_iban")
        connection.execute("ALTER TABLE accounts DROP COLUMN iban")
        connection.execute("UPDATE movements SET description = 'Acquisto simulato' WHERE id = 2")
        connection.execute(
            "UPDATE movements SET description = 'Bonifico simulato' WHERE transfer_reference = ?",
            (proposal.reference,),
        )
    upgrade_database(db_path)
    upgrade_database(db_path)
    assert "1199,00 EUR" in bank.balance()
    assert "Pagamento carta · Nike" in bank.movements(5, None)
    assert "Bonifico a Mario Rossi" in bank.movements(5, None)
    assert len(bank.beneficiaries()) == 3
    assert len(Banking(db_path, "CL002").beneficiaries()) == 3
    assert "86,00 GBP" in bank.exchange("EUR", "GBP", "100")
    with sqlite.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(DISTINCT iban) FROM accounts").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM movements").fetchone()[0] == 5
        assert connection.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM stocks").fetchone()[0] == 3
