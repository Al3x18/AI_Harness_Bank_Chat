"""Verifica il ciclo agentico con risposte deterministiche e server MCP reale."""

import asyncio
import logging
from pathlib import Path

import pytest
from anyio import BrokenResourceError
from conftest import DEMO_IBAN, KEY, session

from bank_chat.harness.ai_model import ModelReply, load_settings
from bank_chat.harness.harness import Harness, logged, supported_preview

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
@pytest.mark.parametrize(
    ("question", "changes", "accepted"),
    [
        (REQUEST, {}, True),
        (REQUEST.replace("50 euro", "50 dollari"), {}, False),
        (REQUEST.replace("Vorrei", "Non voglio"), {}, False),
        (REQUEST, {"amount": "55"}, False),
        (REQUEST, {"beneficiary": "Laura Verdi"}, False),
        (REQUEST + " oppure 70 euro", {}, False),
        (REQUEST.replace("50 euro", "50,00€"), {"amount": "50.00"}, True),
    ],
)
def test_proposal_uses_only_customer_supplied_fields(
    question: str, changes: dict, accepted: bool
) -> None:
    """Rileva dati assenti, inventati, ambigui o in valuta diversa."""
    assert supported_preview(question, PROPOSAL | changes) is accepted


@pytest.mark.use_case("UC02")
@pytest.mark.use_case("UC06")
@pytest.mark.use_case("UC07")
def test_local_refusals_and_no_model_for_confirmation(db_path: Path) -> None:
    """Le richieste fuori ambito e la conferma non consumano chiamate al modello."""

    async def check() -> None:
        """Verifica che si acceda al tool di scrittura solo dopo un sì esplicito."""
        model = Scripted(proposal("preview_transfer", PROPOSAL))
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            assert "fuori ambito" in (await harness.run("Investi 50 euro in Apple")).text
            assert "soltanto il conto" in (await harness.run("Saldo di un altro cliente")).text
            assert "soltanto il conto" in (await harness.run("Saldo del conto AC002")).text
            preview = await harness.run(REQUEST)
            assert preview.pending_reference
            refused = await harness.decide(preview.pending_reference, confirmed=False)
            assert "annullato" in refused.text
            assert (
                "Non c’è" in (await harness.decide(preview.pending_reference, confirmed=True)).text
            )
            assert len(model.messages) == 1
            assert [tool["function"]["name"] for tool in model.tools[0]] == ["preview_transfer"]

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
            converted = await harness.run("E 100 dollari quanti euro sono?")
            assert "90,91 EUR" in converted.text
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


def test_model_can_be_changed_in_toml(tmp_path: Path) -> None:
    """La configurazione seleziona un modello compatibile senza toccare i sorgenti."""
    config = tmp_path / "model.toml"
    content = Path("config.toml").read_text()
    config.write_text(content.replace("qwen2.5:3b", "altro-modello:3b"))
    assert load_settings(config).name == "altro-modello:3b"
    config.write_text(content.replace("temperature = 0.0", 'temperature = "0.0"'))
    with pytest.raises(ValueError, match="temperature"):
        load_settings(config)
