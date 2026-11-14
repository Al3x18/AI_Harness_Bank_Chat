"""Verifica che l’API web riusi il flusso MCP e isoli conto e conferme."""

from pathlib import Path

import pytest
from conftest import DEMO_IBAN
from fastapi.testclient import TestClient

from bank_chat.api.app import create_app
from bank_chat.backend.database.sqlite import connect
from bank_chat.harness.ai_model import ModelReply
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

    async def complete(self: OllamaModel, messages: list[dict], tools: list[dict]) -> ModelReply:
        """Propone il saldo o un bonifico sintetico a partire dalla domanda.

        Parametri:
            self: adattatore Ollama sostituito nel test; non viene chiamato il servizio locale.
            messages: messaggi dell’harness, di cui legge la domanda corrente.
            tools: catalogo consentito, controllato prima di restituire la proposta.
        Restituisce:
            ModelReply per saldo o bonifico con dati prefissati. Il riconoscimento per parola
            appartiene solo a questa simulazione e non al codice applicativo.
        """
        assert messages[-1]["role"] == "user"
        if "bonifico" in messages[-1]["content"]:
            name = "preview_transfer"
            args = {"amount": "50", "beneficiary": "Mario Rossi", "iban": DEMO_IBAN}
        else:
            name, args = "get_balance", {}
        assert name in [item["function"]["name"] for item in tools]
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
    assert "22,00 EUR" in result.json()["text"]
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
