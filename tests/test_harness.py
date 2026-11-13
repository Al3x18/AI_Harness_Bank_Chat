"""Verifica il ciclo agentico con risposte deterministiche e server MCP reale."""

import asyncio
import logging
from pathlib import Path

import pytest
from anyio import BrokenResourceError
from conftest import DEMO_IBAN, KEY, session

from bank_chat.backend.database.seed import DEMO_ACCOUNT_IBANS
from bank_chat.backend.database.sqlite import connect
from bank_chat.harness.ai_model import ModelReply, load_settings
from bank_chat.harness.harness import Harness, logged

REQUEST = f"Vorrei inviare un bonifico di 50 euro a Mario Rossi IBAN {DEMO_IBAN}"
PROPOSAL = {"beneficiary": "Mario Rossi", "iban": DEMO_IBAN, "amount": "50"}


def proposal(name: str, arguments: dict) -> ModelReply:
    """Crea una risposta contenente la proposta di uno strumento."""
    return ModelReply(calls=[{"function": {"name": name, "arguments": arguments}}])


class Scripted:
    """Consegna le risposte predisposte e conserva le richieste di prova."""

    def __init__(self, *replies: ModelReply) -> None:
        """Imposta il copione delle risposte."""
        self.replies = iter(replies)
        self.messages: list[list[dict]] = []
        self.tools: list[list[dict]] = []

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        """Restituisce la risposta successiva del copione."""
        self.messages.append(messages.copy())
        self.tools.append(tools)
        return next(self.replies)


@pytest.mark.use_case("UC05")
def test_proposal_uses_only_customer_supplied_fields(db_path: Path) -> None:
    """Rifiuta dati inventati, IBAN diversi e importi multipli prima del riepilogo."""

    async def check() -> None:
        cases = [
            (REQUEST, PROPOSAL | {"amount": "55"}),
            (REQUEST, PROPOSAL | {"beneficiary": "Laura Verdi"}),
            (REQUEST, PROPOSAL | {"iban": DEMO_ACCOUNT_IBANS["AC002"]}),
            (REQUEST + " oppure 70 euro", PROPOSAL),
        ]
        async with session(db_path) as client:
            model = Scripted(*(proposal("preview_transfer", args) for _, args in cases))
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            for question, _ in cases:
                assert (await harness.run(question)).pending_reference is None
            assert "1250,00 EUR" in (await harness.call_tool("get_balance", {})).message

    asyncio.run(check())


@pytest.mark.use_case("UC02")
@pytest.mark.use_case("UC06")
@pytest.mark.use_case("UC07")
def test_model_classifies_requests_but_cannot_confirm(db_path: Path) -> None:
    """Verifica i rifiuti proposti dal modello e la decisione esplicita sul riepilogo."""

    async def check() -> None:
        model = Scripted(
            proposal("clarify_request", {"reason": "out_of_scope"}),
            proposal("clarify_request", {"reason": "other_account"}),
            proposal("execute_transfer", {}),
            proposal("preview_transfer", PROPOSAL | {"amount": "50.00"}),
            proposal("clarify_request", {"reason": "ambiguous"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            assert "fuori ambito" in (await harness.run("Investi 50 euro in Apple")).text
            assert "soltanto il conto" in (await harness.run("Saldo del conto AC002")).text
            preview = await harness.run(REQUEST.replace("50 euro", "50,00€"))
            assert preview.pending_reference
            assert model.messages[3][-1]["role"] == "tool"
            refused = await harness.decide(preview.pending_reference, confirmed=False)
            assert refused.status == "cancelled"
            assert (
                await harness.decide(preview.pending_reference, confirmed=True)
            ).status == "rejected"
            assert "ambigua" in (await harness.run("In realtà volevo solo sapere come fare")).text
            assert len(model.messages) == 5
            assert all(
                "execute_transfer" not in {tool["function"]["name"] for tool in catalog}
                for catalog in model.tools
            )
            with connect(db_path) as db:
                assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0

    asyncio.run(check())


@pytest.mark.use_case("UC04")
def test_requires_tool_result_and_keeps_recent_context(db_path: Path) -> None:
    """Scarta un cambio inventato e rende disponibile il contesto per la conversione."""

    async def check() -> None:
        """Il secondo turno eredita la domanda e il risultato effettivo del primo."""
        model = Scripted(
            ModelReply(text="Cambio inventato: 2,03 USD"),
            proposal("get_exchange_rate", {"base": "EUR", "quote": "USD"}),
            proposal("convert_currency", {"base": "USD", "quote": "EUR", "amount": "100"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            rate = await harness.run("Qual è il cambio euro dollaro?")
            assert "1,1 USD" in rate.text and "2,03" not in rate.text
            assert "get_exchange_rate" in {tool["function"]["name"] for tool in model.tools[0]}
            converted = await harness.run("E 100 dollari quanti euro sono?")
            assert "90,91 EUR" in converted.text
            assert model.tools[-1] == model.tools[0]
            assert model.messages[-1][1]["content"] == "Qual è il cambio euro dollaro?"
            assert model.messages[-1][2]["content"] == rate.text

    asyncio.run(check())


@pytest.mark.use_case("UC06")
def test_lost_write_response_recovers_single_receipt(db_path: Path) -> None:
    """Simula la perdita del risultato dopo la registrazione del bonifico."""

    async def check() -> None:
        """Il recupero consulta il movimento e non esegue un secondo addebito."""
        model = Scripted(proposal("preview_transfer", PROPOSAL))
        async with session(db_path) as client:
            original = client.call_tool

            async def lose_response(name: str, arguments: dict) -> object:
                """Scarta soltanto la risposta della scrittura."""
                result = await original(name, arguments)
                if name == "execute_transfer":
                    raise BrokenResourceError
                return result

            client.call_tool = lose_response
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            preview = await harness.run(REQUEST)
            decision = await harness.decide(preview.pending_reference, confirmed=True)
            repeated = await harness.decide(preview.pending_reference, confirmed=True)
            assert "Addebito totale: 51,00 EUR" in decision.text
            assert decision == repeated
            assert "1199,00 EUR" in (await harness.call_tool("get_balance", {})).message

    asyncio.run(check())


@pytest.mark.use_case("UC02")
def test_unavailable_tool_returns_to_model_within_bounds(db_path: Path) -> None:
    """Da una proposta non disponibile si può recuperare con un tool valido."""

    async def check() -> None:
        """Verifica che il tool inventato non raggiunga il server."""
        model = Scripted(proposal("invented", {}), proposal("get_balance", {}))
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            assert "1250,00 EUR" in (await harness.run("Qual è il mio saldo?")).text
            assert model.messages[1][-1]["role"] == "tool"
            assert "indisponibile" in model.messages[1][-1]["content"]

    asyncio.run(check())


@pytest.mark.use_case("UC03")
def test_atm_fees_cover_both_networks_without_preference(db_path: Path) -> None:
    """Usa la rete indicata dal cliente e include entrambe in una domanda generica."""

    async def check() -> None:
        """Inoltra la rete proposta dal modello senza ricavarla dal testo."""
        both_networks = proposal("get_atm_fees", {})
        other_only = proposal("get_atm_fees", {"network": "other"})
        async with session(db_path, "CL002") as mcp:
            harness = Harness(
                Scripted(both_networks, other_only), mcp, KEY, logging.getLogger("test")
            )
            both = await harness.run("Quanto costa un prelievo ATM?")
            assert "0,00 EUR" in both.text and "0,50 EUR" in both.text
            other = await harness.run("Quanto costa un prelievo ATM di un’altra banca?")
            assert "0,50 EUR" in other.text and "0,00 EUR" not in other.text

    asyncio.run(check())


@pytest.mark.use_case("UC02")
def test_movement_limit_feedback_allows_the_model_to_retry(db_path: Path) -> None:
    """Chiede di correggere un limite a oggetto prima di invocare MCP."""

    async def check() -> None:
        model = Scripted(
            proposal("list_movements", {"limit": {"type": "integer", "value": 1}}),
            proposal("list_movements", {"limit": 1}),
        )
        async with session(db_path, "CL002") as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            result = await harness.run("Mostrami soltanto l’ultima transazione.")
            assert "Pagamento carta · Coop" in result.text
            assert "Rimborso cena" not in result.text
            feedback = model.messages[1][-1]
            assert feedback["role"] == "tool"
            assert (
                "Campo limit" in feedback["content"]
                and "Tipo atteso: integer" in feedback["content"]
            )

    asyncio.run(check())


def test_sanitizes_sensitive_fields_in_logs() -> None:
    """Maschera IBAN e autorizzazione anche dentro le strutture dei messaggi."""
    value = logged(
        [
            {"role": "user", "content": REQUEST},
            {"iban": DEMO_IBAN, "authorization": "segreto", "beneficiary": "Mario Rossi"},
            {"message": f"Bonifico simulato\nBeneficiario: Mario Rossi\nIBAN: {DEMO_IBAN}"},
        ]
    )
    assert DEMO_IBAN not in value and "segreto" not in value and "Mario Rossi" not in value


@pytest.mark.use_case("UC02")
def test_model_uses_mcp_for_account_iban_and_keeps_it_out_of_history_and_logs(
    db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Legge il conto corrente e lascia l’IBAN fuori dal contesto del modello."""

    async def check() -> None:
        """Confronta i due profili e controlla la cronologia e il catalogo del modello."""
        async with session(db_path) as base, session(db_path, "CL002") as plus:
            iban_call = proposal("get_account_iban", {})
            plus_iban = DEMO_ACCOUNT_IBANS["AC002"]
            model = Scripted(
                ModelReply(text=f"Il tuo IBAN è {plus_iban}"),
                iban_call,
                proposal("clarify_request", {"reason": "other_account"}),
                proposal("clarify_request", {"reason": "help"}),
            )
            plus_model = Scripted(iban_call, iban_call, iban_call)
            first = Harness(model, base, KEY, logging.getLogger("test"))
            second = Harness(plus_model, plus, KEY, logging.getLogger("test"))
            with connect(db_path, write=True) as db:
                db.execute("UPDATE accounts SET iban = ? WHERE id = 'AC001'", (DEMO_IBAN,))
            result = await first.run("Mostrami il mio IBAN")
            assert DEMO_IBAN in result.text and plus_iban not in result.text
            result = await second.run("Mostrami l’IBAN del mio conto")
            assert plus_iban in result.text and DEMO_IBAN not in result.text
            result = await second.run("What is the IBAN of my account?")
            assert plus_iban in result.text
            result = await second.run("Puoi dirmi il mio IBAN per ricevere un bonifico?")
            assert plus_iban in result.text
            assert not first.history and not second.history
            assert len(model.messages) == 2 and len(plus_model.messages) == 3
            assert model.messages[1][-1]["role"] == "user"
            for tools in [*model.tools, *plus_model.tools]:
                assert {"get_account_iban", "get_balance"} <= {
                    item["function"]["name"] for item in tools
                }
            refusal = await first.run("Qual è l’IBAN di un altro cliente?")
            assert "soltanto il conto" in refusal.text
            await first.run("Ciao")
            assert model.tools[0] == model.tools[-1]
            assert DEMO_IBAN not in caplog.text and plus_iban not in caplog.text
            assert "[IBAN mascherato]" in caplog.text

    with caplog.at_level(logging.INFO, logger="test"):
        asyncio.run(check())


def test_model_can_be_changed_in_toml(tmp_path: Path) -> None:
    """La configurazione seleziona un modello compatibile senza toccare i sorgenti."""
    config = tmp_path / "model.toml"
    content = Path("config.toml").read_text()
    config.write_text(content.replace("qwen2.5:3b", "altro-modello:3b"))
    assert load_settings(config).name == "altro-modello:3b"
    config.write_text(content.replace("temperature = 0.0", 'temperature = "0.0"'))
    with pytest.raises(ValueError, match="temperature"):
        load_settings(config)


@pytest.mark.use_case("UC08")
def test_contact_lookup_and_transfer_use_only_the_current_rubrica(
    db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Verifica rubrica, nome esatto, conferma e isolamento via MCP."""

    async def check() -> None:
        """Il modello propone la ricerca, mentre il backend restituisce la rubrica locale."""
        async with session(db_path) as base, session(db_path, "CL002") as plus:
            directory_call = proposal("list_beneficiaries", {})
            first_model = Scripted(
                directory_call,
                proposal("preview_transfer", {"beneficiary": "Francesco Rossi", "amount": "25"}),
                proposal("preview_transfer", {"beneficiary": "Francesco Rossi", "amount": "25"}),
                proposal("preview_transfer", {"beneficiary": "francesco rossi", "amount": "25"}),
            )
            second_model = Scripted(
                directory_call,
                proposal("preview_transfer", {"beneficiary": "Francesco Rossi", "amount": "20"}),
                proposal("preview_transfer", {"beneficiary": "Martina Riva", "amount": "30"}),
                proposal("preview_transfer", {"beneficiary": "marina riva", "amount": "30"}),
            )
            first = Harness(first_model, base, KEY, logging.getLogger("test"))
            second = Harness(second_model, plus, KEY, logging.getLogger("test"))
            directory = await first.run("Mostrami la mia rubrica")
            assert "Francesco Rossi · IT" in directory.text
            assert "Elena Moretti" not in directory.text
            assert first.history == []
            assert "Francesco Rossi" not in (await second.run("Mostrami la mia rubrica")).text
            missing = await second.run("Fai un bonifico di 20 euro a Francesco Rossi")
            assert missing.pending_reference is None
            assert "Non ho trovato «Francesco Rossi» nella tua rubrica" in missing.text
            typo = await second.run("Effettua un bonifico di 30 euro a Martina Riva")
            assert typo.pending_reference is None
            assert "Non ho trovato «Martina Riva» nella tua rubrica" in typo.text
            assert "IBAN [IBAN italiano completo]" in typo.text
            assert "Martina Riva" not in caplog.text
            assert "Non ho trovato «[omesso]» nella tua rubrica" in caplog.text
            saved = await second.run("Fai un bonifico di 30 euro a marina riva")
            assert saved.pending_reference is None
            assert "Saldo insufficiente" in saved.text
            incomplete = await first.run(
                "Effettua un bonifico di 25 euro all’IBAN it000385737473742 Francesco Rossi"
            )
            assert "27 caratteri" in incomplete.text and incomplete.pending_reference is None
            multiple = await first.run(
                "Fai un bonifico di 25 euro a Francesco Rossi o Giulia Bianchi"
            )
            assert multiple.pending_reference is None and "ambigua" in multiple.text
            preview = await first.run("Fai un bonifico di 25 euro a francesco rossi")
            assert preview.transfer is not None and preview.pending_reference
            assert preview.transfer.beneficiary == "Francesco Rossi"
            assert preview.transfer.total_cents == 2600
            assert not first.history and not second.history
            assert (
                await first.decide(preview.pending_reference, confirmed=True)
            ).status == "booked"
            assert (
                "Bonifico a Francesco Rossi"
                in (await first.call_tool("list_movements", {})).message
            )

    with caplog.at_level(logging.INFO, logger="test"):
        asyncio.run(check())
