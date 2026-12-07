"""Verifica che l’API web riusi il flusso MCP e isoli conto e conferme."""

import json
from datetime import datetime
from pathlib import Path

import pytest
from anyio import BrokenResourceError
from conftest import DEMO_IBAN
from fastapi.testclient import TestClient

from bank_chat.api.app import create_app
from bank_chat.backend.database.sqlite import connect
from bank_chat.backend.mcp_server import Result
from bank_chat.harness.ai_model import ModelReply
from bank_chat.harness.harness import Harness
from bank_chat.harness.session import OllamaModel


@pytest.fixture
def web_client(db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Simula la risposta di Ollama mantenendo API, client MCP e SQLite reali.

    Parametri:
        db_path: database temporaneo popolato dalla fixture.
        tmp_path: cartella temporanea per i log della sessione web.
        monkeypatch: strumento pytest che sostituisce complete() e ripristina il metodo a fine test.
    Fornisce:
        TestClient per chiamare l’API senza avviare un server HTTP esterno.
        Il contesto avvia e chiude le risorse dell’app; solo il modello è simulato.
    """

    async def complete(
        self: OllamaModel,
        messages: list[dict],
        tools: list[dict],
        *,
        response_schema: dict | None = None,
    ) -> ModelReply:
        """Propone una chiamata di prova per la domanda corrente.

        Parametri:
            self: adattatore Ollama sostituito nel test; non viene chiamato il servizio locale.
            messages: messaggi dell’harness, di cui legge la domanda corrente.
            tools: catalogo consentito, controllato prima di restituire la proposta.
            response_schema: formato da rispettare nella risposta di aiuto simulata.
        Restituisce:
            ModelReply con argomenti prefissati per ogni scenario della prova.
        """
        assert messages[-1]["role"] == "user"
        question = messages[-1]["content"]
        if not tools:
            assert question.startswith("Cosa puoi fare in questa chat?\n")
            assert len(messages) == 2 and messages[0]["role"] == "system"
            guide_context = question
            assert "execute_stock_order" not in guide_context and "get_profile" not in guide_context
            assert response_schema is not None
            keys = response_schema["required"]
            descriptions = [
                line.partition(". ")[2]
                for line in guide_context.splitlines()
                if line.partition(". ")[0].isdigit()
            ]
            assert len(descriptions) == sum(key.isdigit() for key in keys)
            guide = {
                str(index): f"Esempio generato per {desc}"
                for index, desc in enumerate(descriptions, start=1)
            }
            if "conferma" in keys:
                guide["conferma"] = "Dopo il riepilogo, usa i pulsanti Conferma e Annulla."
            return ModelReply(text=json.dumps(guide))
        if question == "Cosa puoi fare in questa chat?":
            name, args = "clarify_request", {"reason": "help"}
        elif "bonifico" in question:
            name = "preview_transfer"
            args = {"amount": "50", "beneficiary": "Mario Rossi", "iban": DEMO_IBAN}
        elif question == "Quali azioni posso acquistare?":
            name, args = "list_stocks", {}
        elif question == "Voglio 100€ in azioni Apple":
            name, args = "preview_stock_budget", {"stock": "Apple", "budget_eur": "100"}
        elif question == "Voglio vendere 100€ di azioni Apple":
            name, args = "preview_stock_sale_amount", {"stock": "Apple", "value_eur": "100"}
        elif question == "Mostrami le mie azioni":
            name, args = "list_stock_positions", {}
        else:
            name, args = "get_balance", {}
        available = {item["function"]["name"] for item in tools}
        assert name in available
        assert {"execute_stock_order", "execute_transfer"}.isdisjoint(available)
        return ModelReply(calls=[{"function": {"name": name, "arguments": args}}])

    monkeypatch.setattr(OllamaModel, "complete", complete)
    with TestClient(create_app(db_path, logs=tmp_path / "logs")) as client:
        yield client


def start_chat(client: TestClient, profile: str) -> dict[str, str]:
    """Seleziona un profilo e restituisce l’intestazione di quella scheda.

    Parametri:
        client: client HTTP di test che conserva il cookie della sessione.
        profile: identificativo sintetico da selezionare, per esempio CL001.
    Restituisce:
        Dizionario con X-Chat-Context da inviare nelle richieste della pagina simulata.
        Verifica prima lo stato 201 e il cookie HTTP-only, aprendo una sessione reale MCP.
    """
    response = client.post("/api/session", json={"profile": profile})
    assert response.status_code == 201
    assert "HttpOnly" in response.headers["set-cookie"]
    return {"X-Chat-Context": response.json()["context"]}


@pytest.mark.use_case("UC01")
def test_profile_options_show_initial_balances_and_active_fees(
    web_client: TestClient, db_path: Path
) -> None:
    """Confronta i profili pubblici usando saldi del seed e tariffe del database temporaneo."""
    with connect(db_path, write=True) as db:
        db.execute("UPDATE accounts SET balance_cents = 12 WHERE id = 'AC002'")
        db.execute(
            """UPDATE fees SET amount_cents = 75
               WHERE plan_id = 'PLUS' AND operation = 'atm' AND network = 'other'"""
        )
    response = web_client.get("/api/profile-options")
    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "CL001",
            "name": "Conto Base",
            "starting_balance_cents": 125_000,
            "transfer_fee_cents": 100,
            "other_atm_fee_cents": 150,
        },
        {
            "id": "CL002",
            "name": "Conto Plus",
            "starting_balance_cents": 500_000,
            "transfer_fee_cents": 0,
            "other_atm_fee_cents": 75,
        },
    ]


def test_quick_help_returns_the_model_guide(web_client: TestClient) -> None:
    """Invia la domanda del pulsante all'API e verifica il testo generato dal modello simulato."""
    headers = start_chat(web_client, "CL001")
    response = web_client.post(
        "/api/messages", json={"text": "Cosa puoi fare in questa chat?"}, headers=headers
    )
    assert response.status_code == 200
    lines = response.json()["text"].splitlines()
    assert any("saldo del cliente" in line for line in lines)
    assert any("vendita per controvalore" in line for line in lines)
    assert lines[-1] == "Dopo il riepilogo, usa i pulsanti Conferma e Annulla."
    assert sum(line.startswith("• ") for line in lines) == 15
    assert response.json()["pending_reference"] is None


@pytest.mark.use_case("UC01")
@pytest.mark.use_case("UC02")
def test_select_profile_clears_previous_context(web_client: TestClient) -> None:
    """Verifica nome, timestamp, conto e blocco delle richieste della scheda precedente.

    Parametri:
        web_client: client HTTP di test con API, MCP e DB reali e modello simulato.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    assert web_client.get("/api/session").status_code == 401
    old = start_chat(web_client, "CL001")
    base = web_client.get("/api/session").json()["chat"]
    assert base["profile"]["plan"] == "Conto Base"
    assert base["profile"]["account"] == "•••001"
    assert base["profile"]["name"]
    assert base["opened_at"].endswith("Z")
    new = start_chat(web_client, "CL002")
    result = web_client.post("/api/messages", json={"text": "Quanto ho sul conto?"}, headers=new)
    assert "5000,00 EUR" in result.json()["text"]
    assert web_client.post("/api/messages", json={"text": "Saldo"}, headers=old).status_code == 409
    assert web_client.delete("/api/session", headers=new).status_code == 204
    assert web_client.get("/api/session").status_code == 401


@pytest.mark.use_case("UC05")
@pytest.mark.use_case("UC06")
def test_web_transfer_cancel_and_confirm_twice(web_client: TestClient, db_path: Path) -> None:
    """Controlla la ripresa del riepilogo e una sola scrittura dopo la conferma.

    Parametri:
        web_client: client HTTP di test con API, MCP e DB reali e modello simulato.
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    headers = start_chat(web_client, "CL001")
    question = {"text": f"Vorrei fare un bonifico di 50 euro a Mario Rossi IBAN {DEMO_IBAN}"}
    preview = web_client.post("/api/messages", json=question, headers=headers).json()
    assert preview["transfer"]["total_cents"] == 5100
    assert preview["transfer"]["beneficiary"] == "Mario Rossi"
    assert web_client.get("/api/session").json()["pending"] == preview

    decision = {"reference": preview["pending_reference"], "confirmed": False}
    cancelled = web_client.post("/api/transfer/decision", json=decision, headers=headers)
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["receipt"] is None
    assert web_client.get("/api/session").json()["pending"] is None
    with connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0

    preview = web_client.post("/api/messages", json=question, headers=headers).json()
    decision = {"reference": preview["pending_reference"], "confirmed": True}
    first = web_client.post("/api/transfer/decision", json=decision, headers=headers)
    again = web_client.post("/api/transfer/decision", json=decision, headers=headers)
    assert first.json()["status"] == "booked"
    assert again.json() == first.json()
    assert web_client.get("/api/session").json()["decision"] == first.json()
    reference = first.json()["receipt_reference"]
    receipt = first.json()["receipt"]
    assert receipt == {
        "reference": reference,
        "account": "•••001",
        "beneficiary": "Mario Rossi",
        "masked_iban": "•••0000",
        "amount_cents": 5000,
        "fee_cents": 100,
        "total_cents": 5100,
        "balance_cents": 119900,
    }
    assert "Saldo disponibile: 1199,00 EUR" in first.json()["text"]
    assert web_client.get(f"/api/receipts/{reference}", headers=headers).json() == first.json()
    with connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 1
        assert (
            db.execute("SELECT balance_cents FROM accounts WHERE id = 'AC001'").fetchone()[0]
            == 119900
        )

    headers = start_chat(web_client, "CL002")
    result = web_client.get(f"/api/receipts/{reference}", headers=headers)
    assert result.json()["status"] == "uncertain"
    assert result.json()["receipt"] is None
    assert "Mario Rossi" not in result.json()["text"]


@pytest.mark.use_case("UC09")
def test_web_stock_order_cancel_confirm_and_recover(web_client: TestClient, db_path: Path) -> None:
    """Verifica catalogo, acquisto e vendita frazionari attraverso l’API e il server MCP.

    Usa il client HTTP di test e il suo database temporaneo. Verifica i dettagli
    delle schede, l’annullamento, la conferma ripetuta e il recupero della ricevuta.
    Restituisce None dopo aver controllato l’addebito, l’accredito e la posizione.
    """
    headers = start_chat(web_client, "CL001")
    stocks = web_client.post(
        "/api/messages", json={"text": "Quali azioni posso acquistare?"}, headers=headers
    ).json()
    assert "Apple (AAPL) · 190,00 EUR" in stocks["text"]
    assert "UniCredit (UCG) · 40,00 EUR" in stocks["text"]
    assert "NVIDIA (NVDA) · 125,00 EUR" in stocks["text"]

    request = {"text": "Voglio 100€ in azioni Apple"}
    preview = web_client.post("/api/messages", json=request, headers=headers).json()
    assert preview["pending_reference"] and "0,526315 azioni" in preview["text"]
    assert preview["stock_side"] == "buy"
    details = preview["stock_order"]
    assert details == {
        "account": "•••001",
        "symbol": "AAPL",
        "name": "Apple",
        "quantity_micros": 526315,
        "price_cents": 19000,
        "fee_cents": 0,
        "total_cents": 10000,
        "quoted_on": details["quoted_on"],
        "expires_at": details["expires_at"],
    }
    assert details["quoted_on"] in stocks["text"]
    assert datetime.fromisoformat(details["expires_at"]).tzinfo is not None
    assert web_client.get("/api/session").json()["pending"] == preview
    decision = {"reference": preview["pending_reference"], "confirmed": False}
    path = "/api/operations/decision"
    assert web_client.post(path, json=decision, headers=headers).json()["status"] == "cancelled"
    with connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM stock_orders").fetchone()[0] == 0

    preview = web_client.post("/api/messages", json=request, headers=headers).json()
    reference = preview["pending_reference"]
    decision = {"reference": reference, "confirmed": True}
    first = web_client.post(path, json=decision, headers=headers).json()
    assert first["status"] == "booked" and "1150,00 EUR" in first["text"]
    assert web_client.post(path, json=decision, headers=headers).json() == first
    assert web_client.get(f"/api/receipts/{reference}", headers=headers).json() == first
    with connect(db_path) as db:
        orders = db.execute(
            """SELECT symbol, quantity_micros, total_cents, amount_cents
               FROM stock_orders JOIN movements ON movement_id = movements.id"""
        ).fetchall()
    assert [tuple(row) for row in orders] == [("AAPL", 526315, 10000, -10000)]

    # L'API deve distinguere la vendita nell'interfaccia e accreditarla solo
    # dopo la conferma, anche se il valore coincide con tutta la posizione.
    sale = {"text": "Voglio vendere 100€ di azioni Apple"}
    preview_sale = web_client.post("/api/messages", json=sale, headers=headers).json()
    assert preview_sale["stock_side"] == "sell"
    assert preview_sale["stock_order"] == {
        **details,
        "expires_at": preview_sale["stock_order"]["expires_at"],
    }
    assert web_client.get("/api/session").json()["pending"] == preview_sale
    assert "Totale da accreditare: 100,00 EUR" in preview_sale["text"]
    reference = preview_sale["pending_reference"]
    cancel = {"reference": reference, "confirmed": False}
    cancelled = web_client.post(path, json=cancel, headers=headers).json()
    assert cancelled["status"] == "cancelled" and "Vendita annullata" in cancelled["text"]
    positions = {"text": "Mostrami le mie azioni"}
    still_held = web_client.post("/api/messages", json=positions, headers=headers).json()
    assert "0,526315 azioni" in still_held["text"]

    new_sale = web_client.post("/api/messages", json=sale, headers=headers).json()
    reference = new_sale["pending_reference"]
    confirmed = {"reference": reference, "confirmed": True}
    sold = web_client.post(path, json=confirmed, headers=headers).json()
    assert sold["status"] == "booked" and "Accredito totale: 100,00 EUR" in sold["text"]
    assert "1250,00 EUR" in sold["text"]
    assert web_client.get(f"/api/receipts/{reference}", headers=headers).json() == sold
    empty = web_client.post("/api/messages", json=positions, headers=headers).json()
    assert "non ci sono azioni" in empty["text"]


@pytest.mark.use_case("UC06")
def test_repeated_confirmation_recovers_uncertain_decision(
    web_client: TestClient, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dopo due risposte perse verifica il recupero della ricevuta anche al refresh.

    Parametri:
        web_client: client della chat con modello simulato e sessione MCP reale.
        db_path: database temporaneo in cui contare i bonifici registrati.
        monkeypatch: fixture che sostituisce call_tool per la durata della prova.
    Esito:
        Restituisce None. Verifica che la conferma ripetuta recuperi la ricevuta,
        che il browser possa rileggerla e che il database contenga un solo bonifico.
    """
    headers = start_chat(web_client, "CL001")
    question = {"text": f"Fai un bonifico di 50 euro a Mario Rossi IBAN {DEMO_IBAN}"}
    preview = web_client.post("/api/messages", json=question, headers=headers).json()
    decision = {"reference": preview["pending_reference"], "confirmed": True}
    original = Harness.call_tool
    calls: list[str] = []

    async def interrupted(self: Harness, name: str, arguments: dict) -> Result | None:
        """Inoltra la chiamata e perde le prime due risposte dopo la conferma.

        Parametri:
            self: harness della sessione web che invoca il metodo sostitutivo.
            name: nome del tool da registrare nella lista calls e invocare.
            arguments: parametri da inoltrare al metodo originale.
        Restituisce:
            Dalla terza chiamata, il Result o None restituito dal metodo originale.
        Errori:
            Solleva BrokenResourceError dopo le prime due invocazioni riuscite
            per simulare la perdita del riscontro di scrittura e della prima lettura.
        """
        calls.append(name)
        result = await original(self, name, arguments)
        if len(calls) <= 2:
            raise BrokenResourceError
        return result

    monkeypatch.setattr(Harness, "call_tool", interrupted)
    endpoint = "/api/transfer/decision"
    assert web_client.post(endpoint, json=decision, headers=headers).json()["status"] == "uncertain"
    recovered = web_client.post(endpoint, json=decision, headers=headers).json()
    assert recovered["status"] == "booked"
    assert web_client.get("/api/session").json()["decision"] == recovered
    assert web_client.post(endpoint, json=decision, headers=headers).json() == recovered
    assert calls == ["execute_transfer", "list_movements", "list_movements"]
    with connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 1


def test_rejects_cross_site_requests(web_client: TestClient) -> None:
    """Le richieste browser provenienti da un altro sito non aprono sessioni.

    Parametri:
        web_client: client HTTP di test con API, MCP e DB reali e modello simulato.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    response = web_client.post(
        "/api/session", json={"profile": "CL001"}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert response.status_code == 403
