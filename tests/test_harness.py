"""Verifica il ciclo agentico con risposte deterministiche e server MCP reale."""

import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from anyio import BrokenResourceError
from conftest import DEMO_IBAN, KEY, session
from ollama import AsyncClient, ChatResponse

from bank_chat.backend.database.seed import DEMO_ACCOUNT_IBANS
from bank_chat.backend.database.sqlite import connect
from bank_chat.harness.ai_model import ModelReply, OllamaModel, load_settings
from bank_chat.harness.harness import Harness, logged, supplied_stock_data, supplied_transfer_data

REQUEST = f"Vorrei inviare un bonifico di 50 euro a Mario Rossi IBAN {DEMO_IBAN}"
PROPOSAL = {"beneficiary": "Mario Rossi", "iban": DEMO_IBAN, "amount": "50"}


def proposal(name: str, arguments: dict) -> ModelReply:
    """Crea una risposta contenente la proposta di uno strumento.

    Parametri:
        name: nome del tool che il modello simulato deve proporre.
        arguments: parametri proposti, anche errati quando il test verifica un rifiuto.
    Restituisce:
        ModelReply con una sola chiamata; non esegue alcun tool.
    """
    return ModelReply(calls=[{"function": {"name": name, "arguments": arguments}}])


class Scripted:
    """Consegna le risposte predisposte e conserva le richieste di prova."""

    def __init__(self, *replies: ModelReply) -> None:
        """Imposta il copione delle risposte.

        Parametri:
            replies: sequenza di ModelReply da restituire nell’ordine durante il test.
        Effetti:
            Prepara il copione e le liste delle richieste osservate. Non restituisce valori
            e non comunica con Ollama.
        """
        self.replies = iter(replies)
        self.messages: list[list[dict]] = []
        self.tools: list[list[dict]] = []

    async def complete(
        self, messages: list[dict], tools: list[dict], *, response_schema: dict | None = None
    ) -> ModelReply:
        """Restituisce la risposta successiva del copione.

        Parametri:
            messages: messaggi preparati dall’harness, conservati per le asserzioni.
            tools: catalogo mostrato al modello, conservato per verificarne il contenuto.
            response_schema: eventuale formato richiesto per una guida informativa.
        Restituisce:
            La successiva ModelReply del copione; la sequenza deve coprire tutte le chiamate.
            Registra le richieste in memoria senza usare il modello locale.
        """
        self.messages.append(messages.copy())
        self.tools.append(tools)
        return next(self.replies)


@pytest.mark.use_case("UC05")
def test_proposal_uses_only_customer_supplied_fields(db_path: Path) -> None:
    """Rifiuta dati inventati, IBAN diversi e importi multipli prima del riepilogo.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Esegue in modo asincrono lo scenario della funzione di test esterna.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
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
    """Verifica i rifiuti proposti dal modello e la decisione esplicita sul riepilogo.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Esegue in modo asincrono lo scenario della funzione di test esterna.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = Scripted(
            proposal("clarify_request", {"reason": "out_of_scope"}),
            proposal("clarify_request", {"reason": "other_account"}),
            proposal("execute_transfer", {}),
            proposal("preview_transfer", PROPOSAL | {"amount": "50.00"}),
            proposal("clarify_request", {"reason": "ambiguous"}),
            proposal("clarify_request", {"reason": "transfer_details"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            assert "fuori ambito" in (await harness.run("Consigliami dove investire")).text
            assert "soltanto il conto" in (await harness.run("Saldo del conto AC002")).text
            preview = await harness.run(REQUEST.replace("50 euro", "50,00€"))
            assert preview.pending_reference
            assert model.messages[3][-1]["role"] == "tool"
            refused = await harness.decide(preview.pending_reference, confirmed=False)
            assert refused.status == "cancelled"
            assert (
                await harness.decide(preview.pending_reference, confirmed=True)
            ).status == "rejected"
            unclear = await harness.run("In realtà volevo solo sapere come fare")
            assert unclear.text == "Non ho capito a cosa ti riferisci. Puoi precisare?"
            incomplete = await harness.run("Vorrei fare un bonifico, ma non ricordo l’IBAN")
            assert "Indica l’importo in euro e il nome completo del beneficiario" in incomplete.text
            assert incomplete.pending_reference is None
            assert len(model.messages) == 6
            assert all(
                "execute_transfer" not in {tool["function"]["name"] for tool in catalog}
                for catalog in model.tools
            )
            with connect(db_path) as db:
                assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0

    asyncio.run(check())


@pytest.mark.use_case("UC09")
@pytest.mark.parametrize(
    ("text", "stock", "mode", "amount", "valid"),
    [
        ("Voglio 100€ in azioni Apple", "Apple", "budget_eur", "100", True),
        ("Voglio spendere €100,50 in AAPL", "AAPL", "budget_eur", "100.50", True),
        ("Voglio acquistare 5 azioni Apple", "Apple", "shares", "5", True),
        ("Acquista una azioni NVIDIA", "NVIDIA", "shares", "1", True),
        ("Acquista un’azione NVIDIA", "NVIDIA", "shares", "1", True),
        ("Acquista tre azioni NVIDIA", "NVIDIA", "shares", "3", True),
        ("Acquista tre azioni NVIDIA", "NVIDIA", "shares", "2", False),
        ("Voglio 5 euro in azioni Apple", "Apple", "shares", "5", False),
        ("Voglio 100 dollari in azioni Apple", "Apple", "budget_eur", "100", False),
        ("Voglio 100€ in azioni Apple", "NVIDIA", "budget_eur", "100", False),
        ("Voglio 100€ in azioni Apple", "Apple", "budget_eur", "10", False),
        ("Voglio 100€ o 5 azioni Apple", "Apple", "budget_eur", "100", False),
    ],
)
def test_stock_proposal_matches_user_data(
    text: str, stock: str, mode: str, amount: str, valid: bool
) -> None:
    """Confronta testo e argomenti proposti con l'esito di validazione atteso."""
    assert supplied_stock_data(text, stock, mode, amount) is valid


@pytest.mark.use_case("UC09")
def test_model_can_correct_stock_tool_choice(db_path: Path) -> None:
    """Verifica che una proposta con unità errata torni al modello prima del preventivo."""

    async def check() -> None:
        """Usa due proposte simulate per una richiesta su un database demo temporaneo."""
        model = Scripted(
            proposal("preview_stock_quantity", {"stock": "Apple", "shares": 100}),
            proposal("preview_stock_budget", {"stock": "Apple", "budget_eur": "100"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            turn = await harness.run("Voglio 100€ in azioni Apple")
            assert turn.pending_reference and "0,526315 azioni" in turn.text
            assert model.messages[-1][-2]["role"] == "tool"
            assert model.messages[-1][-2]["tool_name"] == "preview_stock_quantity"

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_preview_checks_the_buy_or_sell_direction(db_path: Path) -> None:
    """Intercetta un tool di acquisto proposto per una vendita esplicita."""

    async def check() -> None:
        """Usa due proposte simulate per verificare la correzione senza creare un acquisto."""
        model = Scripted(
            proposal("preview_stock_quantity", {"stock": "UniCredit", "shares": 4}),
            proposal("preview_stock_sale_quantity", {"stock": "UniCredit", "shares": 4}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            turn = await harness.run("Voglio vendere 4 azioni UniCredit")
            assert turn.pending_reference is None
            assert "Azioni insufficienti" in turn.text
            assert model.messages[-1][-2]["tool_name"] == "preview_stock_quantity"

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_order_accepts_words_and_the_catalogue_ticker(db_path: Path) -> None:
    """Verifica la quantità in lettere e l'equivalenza fra nome e ticker via MCP."""

    async def check() -> None:
        """Usa due proposte simulate per riprodurre le due richieste su NVIDIA."""
        model = Scripted(
            proposal("preview_stock_quantity", {"stock": "NVIDIA", "shares": 1}),
            proposal("preview_stock_quantity", {"stock": "NVDA", "shares": 1}),
        )
        async with session(db_path) as mcp:
            harness = Harness(model, mcp, KEY, logging.getLogger("test"))
            for question in ("acquista una azioni nvidia", "voglio acquistare 1 azione nvidia"):
                turn = await harness.run(question)
                assert turn.pending_reference and turn.stock_side == "buy"
                assert "NVIDIA (NVDA) · 1 azione" in turn.text
                assert "125,00 EUR" in turn.text

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_clarifications_keep_buy_and_sell_separate(db_path: Path) -> None:
    """Verifica che una nuova richiesta di vendita sostituisca il chiarimento di acquisto."""

    async def check() -> None:
        """Esegue due richieste incomplete per lo stesso titolo con versi opposti."""
        model = Scripted(
            proposal("preview_stock_quantity", {"stock": "NVDA"}),
            proposal("preview_stock_sale_quantity", {"stock": "NVIDIA"}),
            proposal("clarify_request", {"reason": "stock_amount"}),
        )
        async with session(db_path) as mcp:
            harness = Harness(model, mcp, KEY, logging.getLogger("test"))
            buy = await harness.run("Voglio acquistare azioni NVIDIA")
            assert buy.text == "Quanto vuoi spendere in euro o quante azioni vuoi acquistare?"
            sell = await harness.run("Voglio vendere azioni NVIDIA")
            assert sell.text == "Quanto vuoi ricavare in euro o quante azioni vuoi vendere?"
            assert len(harness.stock_draft) == 1
            buy_again = await harness.run("Voglio acquistare azioni NVIDIA")
            assert buy_again.text == buy.text

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_catalogue_and_three_other_reads_are_sent_to_the_model(db_path: Path) -> None:
    """Verifica il limite di quattro letture e la presenza del listino nella cronologia."""

    async def check() -> None:
        """Esegue cinque consultazioni simulate e controlla la richiesta del quinto turno."""
        cases = [
            ("Quali azioni posso acquistare?", proposal("list_stocks", {})),
            ("Quanto ho sul conto?", proposal("get_balance", {})),
            ("Quanto costa un prelievo?", proposal("get_atm_fees", {})),
            ("Quali sono gli orari?", proposal("get_bank_info", {"topic": "orari"})),
            (
                "Qual è il cambio euro dollaro?",
                proposal(
                    "get_exchange_rate",
                    {
                        "base": "EUR",
                        "quote": "USD",
                    },
                ),
            ),
        ]
        model = Scripted(*(reply for _, reply in cases))
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            for question, _ in cases:
                await harness.run(question)
            prompt = model.messages[-1]
            assert [message["content"] for message in prompt[1:-1:2]] == [
                question for question, _ in cases[:4]
            ]
            assert "Apple (AAPL)" in prompt[2]["content"]
            assert [message["content"] for message in harness.history[::2]] == [
                question for question, _ in cases[1:]
            ]

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_order_completes_after_a_clarification(db_path: Path) -> None:
    """Verifica entrambi i tipi di ordine con i dati dichiarati in messaggi successivi."""

    async def check() -> None:
        """Prepara un acquisto per budget e uno a quantità nel conto sintetico."""
        model = Scripted(
            proposal("preview_stock_quantity", {"stock": "Apple"}),
            proposal("preview_stock_budget", {"stock": "Apple", "budget_eur": "100"}),
            proposal("preview_stock_quantity", {"stock": "Apple", "shares": 2}),
            proposal("preview_stock_quantity", {"stock": "NVIDIA", "shares": 2}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            first = await harness.run("Vorrei comprare azioni Apple")
            assert "Quanto vuoi spendere" in first.text and first.pending_reference is None
            budget = await harness.run("Per 100 euro")
            assert budget.pending_reference and "0,526315 azioni" in budget.text
            assert "Vorrei comprare azioni Apple" in [
                message["content"] for message in model.messages[1]
            ]
            await harness.decide(budget.pending_reference, confirmed=False)

            second = await harness.run("Vorrei acquistare 2 azioni")
            assert "Quale titolo" in second.text and second.pending_reference is None
            quantity = await harness.run("NVIDIA")
            assert quantity.pending_reference and "250,00 EUR" in quantity.text
            with connect(db_path) as db:
                assert db.execute("SELECT COUNT(*) FROM stock_orders").fetchone()[0] == 0
            outcome = await harness.decide(quantity.pending_reference, confirmed=True)
            assert outcome.status == "booked" and "1000,00 EUR" in outcome.text

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_draft_does_not_override_a_new_title_or_survive_a_read(db_path: Path) -> None:
    """Rifiuta un titolo vecchio dopo una correzione o dopo il cambio di argomento."""

    async def check() -> None:
        """Fa proporre al modello simulato un titolo superato in due sequenze distinte."""
        clarify = proposal("clarify_request", {"reason": "stock_amount"})
        old_title = proposal("preview_stock_budget", {"stock": "Apple", "budget_eur": "100"})
        model = Scripted(
            clarify,
            old_title,
            ModelReply(),
            clarify,
            proposal("get_balance", {}),
            old_title,
            ModelReply(),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            await harness.run("Vorrei comprare azioni Apple")
            changed = await harness.run("In NVIDIA per 100 euro")
            assert changed.pending_reference is None

            await harness.run("Vorrei comprare azioni Apple")
            assert "1250,00 EUR" in (await harness.run("Quanto ho sul conto?")).text
            stale = await harness.run("Per 100 euro")
            assert stale.pending_reference is None
            assert all(
                message["content"] != "Vorrei comprare azioni Apple"
                for message in model.messages[-1]
            )

    asyncio.run(check())


@pytest.mark.use_case("UC04")
def test_requires_tool_result_and_keeps_recent_context(db_path: Path) -> None:
    """Richiede un tool e rende disponibile il contesto per la conversione.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Il secondo turno eredita la domanda e il risultato effettivo del primo.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = Scripted(
            ModelReply(),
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


@pytest.mark.use_case("UC04")
def test_unavailable_rate_preserves_amount_for_follow_up(db_path: Path) -> None:
    """Verifica la memoria del cambio con un database temporaneo e risposte simulate.

    Parametri:
        db_path: database di prova con il cambio EUR/USD e senza una quotazione EUR/AUD.
    Esito:
        Restituisce None. Le asserzioni verificano che il seguito conservi l’importo
        della conversione precedente, anche quando mancava la quotazione.
    """

    async def check() -> None:
        """Verifica il contesto inviato al modello e il risultato calcolato da MCP.

        Usa db_path del test esterno per aprire la sessione MCP. Restituisce None
        dopo aver verificato il contesto, la conversione e l’esclusione dell’importo invalido.
        """
        model = Scripted(
            proposal("get_balance", {}),
            proposal("convert_currency", {"base": "EUR", "quote": "AUD", "amount": "100"}),
            proposal("convert_currency", {"base": "EUR", "quote": "USD", "amount": "100"}),
            proposal("convert_currency", {"base": "EUR", "quote": "AUD", "amount": "abc"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            balance = await harness.run("Quanto ho sul conto?")
            question = "100 euro in dollari australiani?"
            unavailable = await harness.run(question)
            assert "Nessun tasso disponibile per EUR/AUD" in unavailable.text

            converted = await harness.run("E in dollari?")
            assert "100,00 EUR ≈ 110,00 USD" in converted.text
            context = [message["content"] for message in model.messages[2][1:]]
            assert context[:3] == [
                "Quanto ho sul conto?",
                balance.text,
                question,
            ]
            assert "convert 100 EUR to AUD" in context[3]
            assert unavailable.text in context[3]
            assert context[4:] == ["E in dollari?"]

            history = harness.history.copy()
            invalid = await harness.run("Converti abc euro in dollari australiani")
            assert "Indica un importo positivo" in invalid.text
            assert harness.history == history

    asyncio.run(check())


@pytest.mark.use_case("UC06")
def test_mcp_rejection_remains_a_rejection_in_the_harness(db_path: Path) -> None:
    """Distingue un rifiuto bancario da un esito di scrittura incerto.

    Parametri:
        db_path: database temporaneo della prova.
    Esito:
        Restituisce None; una firma errata deve produrre rejected con il messaggio
        del server, senza registrazioni e senza avviare il recupero di una ricevuta.
    """

    async def check() -> None:
        """Conferma una proposta con una chiave estranea e verifica il saldo.

        Usa db_path del test esterno per confrontare due conferme dello stesso riferimento.
        Restituisce None dopo aver verificato il rifiuto ripetuto e l’assenza di addebiti.
        """
        async with session(db_path) as client:
            model = Scripted(proposal("preview_transfer", PROPOSAL))
            harness = Harness(model, client, "chiave-errata", logging.getLogger("test"))
            preview = await harness.run(REQUEST)
            rejected = await harness.decide(preview.pending_reference, confirmed=True)
            assert rejected.status == "rejected"
            assert rejected.text == "Conferma non autorizzata."
            assert await harness.decide(preview.pending_reference, confirmed=True) == rejected
            with connect(db_path) as db:
                assert db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0
                assert (
                    db.execute("SELECT balance_cents FROM accounts WHERE id = 'AC001'").fetchone()[
                        0
                    ]
                    == 125000
                )

    asyncio.run(check())


@pytest.mark.use_case("UC06")
def test_lost_write_response_recovers_single_receipt(db_path: Path) -> None:
    """Simula la perdita del risultato dopo la registrazione del bonifico.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Il recupero consulta il movimento e non esegue un secondo addebito.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = Scripted(proposal("preview_transfer", PROPOSAL))
        async with session(db_path) as client:
            original = client.call_tool

            async def lose_response(name: str, arguments: dict) -> object:
                """Scarta soltanto la risposta della scrittura.

                Parametri:
                    name: strumento MCP da invocare sul client originale.
                    arguments: parametri inoltrati senza modificarli.
                Restituisce:
                    Il risultato reale per le letture; dopo execute_transfer solleva invece
                    BrokenResourceError, simulando la perdita della risposta dopo l’addebito.
                    Permette di verificare il recupero senza duplicare il bonifico.
                """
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
    """Da una proposta non disponibile si può recuperare con un tool valido.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Verifica che il tool inventato non raggiunga il server.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = Scripted(proposal("invented", {}), proposal("get_balance", {}))
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            assert "1250,00 EUR" in (await harness.run("Qual è il mio saldo?")).text
            assert model.messages[1][-1]["role"] == "tool"
            assert "indisponibile" in model.messages[1][-1]["content"]

    asyncio.run(check())


@pytest.mark.use_case("UC02")
def test_multiple_calls_are_retried_before_execution(db_path: Path) -> None:
    """Con MCP sul database temporaneo verifica che solo la proposta corretta venga eseguita.

    Parametri:
        db_path: percorso del database sintetico usato dal server MCP.
    Esito:
        Restituisce None. Verifica il feedback al modello e che la sola chiamata
        eseguita sia la lettura del saldo proposta nel tentativo successivo.
    """

    async def check() -> None:
        """Conta le chiamate MCP mentre il modello corregge una proposta multipla.

        Usa db_path del test esterno e registra le invocazioni sul client della prova.
        Restituisce None dopo il controllo sul numero e sugli argomenti delle chiamate.
        """
        balance = proposal("get_balance", {})
        invalid = proposal("list_movements", {"limit": 30})
        model = Scripted(ModelReply(calls=balance.calls + invalid.calls), balance)
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            client.call_tool = AsyncMock(wraps=client.call_tool)
            assert "1250,00 EUR" in (await harness.run("Quanto ho sul conto?")).text
            client.call_tool.assert_awaited_once_with("get_balance", {})
            assert "exactly one tool" in model.messages[1][-1]["content"]

    asyncio.run(check())


@pytest.mark.use_case("UC05")
@pytest.mark.parametrize(
    ("text", "amount", "valid"),
    [
        ("25.", "25", True),
        ("25,50.", "25.50", True),
        ("25.50, grazie", "25.50", True),
        ("25 oppure 30.", "25", False),
        ("25,50", "25", False),
        ("25.50.75", "25.50", False),
        ("-25.", "25", False),
    ],
)
def test_transfer_amount_punctuation(text: str, amount: str, valid: bool) -> None:
    """Confronta il numero nel testo con l’importo proposto e verifica l’esito atteso.

    Parametri:
        text: frammento della richiesta con importo e punteggiatura da verificare.
        amount: importo proposto dal modello come stringa decimale.
        valid: valore booleano atteso dal controllo.
    Esito:
        Restituisce None. L’asserzione fallisce se il riscontro differisce da valid.
    """
    assert supplied_transfer_data(f"Paga Mario Rossi {text}", "Mario Rossi", amount) is valid


@pytest.mark.use_case("UC03")
def test_atm_fees_cover_both_networks_without_preference(db_path: Path) -> None:
    """Usa la rete indicata dal cliente e include entrambe in una domanda generica.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Inoltra la rete proposta dal modello senza ricavarla dal testo.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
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
    """Chiede di correggere un limite a oggetto prima di invocare MCP.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Esegue in modo asincrono lo scenario della funzione di test esterna.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = Scripted(
            proposal("list_movements", {"limit": {"type": "integer", "value": "1"}}),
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


@pytest.mark.use_case("UC02")
def test_wrapped_movement_limit_after_a_confirmed_transfer(db_path: Path) -> None:
    """Riproduce il limite incapsulato nel log dopo un bonifico registrato."""

    async def check() -> None:
        """Conferma il bonifico e legge tre movimenti dal server MCP reale."""
        model = Scripted(
            proposal("preview_transfer", PROPOSAL),
            proposal("get_balance", {}),
            proposal(
                "list_movements", {"limit": {"type": "integer", "value": 3}, "reference": None}
            ),
        )
        async with session(db_path) as mcp:
            harness = Harness(model, mcp, KEY, logging.getLogger("test"))
            preview = await harness.run(REQUEST)
            assert preview.pending_reference
            assert (
                await harness.decide(preview.pending_reference, confirmed=True)
            ).status == "booked"
            assert "1199,00 EUR" in (await harness.run("Quanto ho sul conto?")).text
            movements = await harness.run("Mostrami gli ultimi tre movimenti")
            assert len(movements.text.splitlines()) == 3
            assert "Bonifico a Mario Rossi" in movements.text
            assert len(model.messages) == 3

    asyncio.run(check())


@pytest.mark.parametrize("arguments", [None, [], {}])
def test_invalid_arguments_allow_a_corrected_conversion(db_path: Path, arguments: object) -> None:
    """Verifica il recupero da argomenti nulli, non a oggetto o incompleti.

    Parametri:
        db_path: database temporaneo del test.
        arguments: valore invalido proposto dal modello per una conversione.
    Esito:
        Restituisce None; il modello riceve un errore e può proporre una chiamata
        corretta. La conversione usa MCP reale senza modificare il saldo.
    """

    async def check() -> None:
        """Controlla il feedback e la conversione dopo la correzione simulata.

        Usa arguments e db_path del test esterno per proporre prima i parametri errati
        e poi quelli corretti. Restituisce None dopo aver verificato importo e feedback.
        """
        invalid = ModelReply(
            calls=[{"function": {"name": "convert_currency", "arguments": arguments}}]
        )
        model = Scripted(
            invalid,
            proposal("convert_currency", {"amount": "100", "base": "EUR", "quote": "USD"}),
        )
        async with session(db_path) as client:
            harness = Harness(model, client, KEY, logging.getLogger("test"))
            result = await harness.run("100 euro in dollari?")
            assert "100,00 EUR ≈ 110,00 USD" in result.text
            feedback = model.messages[1][-1]
            assert feedback["role"] == "tool"
            if isinstance(arguments, dict):
                assert "Parametri mancanti: amount, base, quote" in feedback["content"]
            else:
                assert "Tipo atteso: object" in feedback["content"]

    asyncio.run(check())


def test_sanitizes_sensitive_fields_in_logs() -> None:
    """Maschera IBAN e autorizzazione anche dentro le strutture dei messaggi.

    Non riceve parametri; prepara i dati di prova all’interno della funzione.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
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
    """Legge il conto corrente e lascia l’IBAN fuori dal contesto del modello.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
        caplog: fixture pytest che cattura i log per verificare il mascheramento dei dati.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Confronta i due profili e controlla la cronologia e il catalogo del modello.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        async with session(db_path) as base, session(db_path, "CL002") as plus:
            iban_call = proposal("get_account_iban", {})
            plus_iban = DEMO_ACCOUNT_IBANS["AC002"]
            model = Scripted(
                ModelReply(),
                iban_call,
                proposal("clarify_request", {"reason": "other_account"}),
                proposal("clarify_request", {"reason": "greeting"}),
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


@pytest.mark.use_case("UC02")
def test_adapter_ignores_invented_text_and_reads_iban_through_mcp(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una risposta Ollama inventata non sostituisce il dato letto dal database.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
        monkeypatch: sostituzioni temporanee di pytest, ripristinate a fine prova.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
    responses = iter(
        [
            {"role": "assistant", "content": "<think>Ipotesi</think>Il tuo IBAN è INVENTATO"},
            {
                "role": "assistant",
                "content": "Ancora INVENTATO",
                "tool_calls": [{"function": {"name": "get_account_iban", "arguments": {}}}],
            },
        ]
    )

    async def fake_chat(self, **kwargs) -> ChatResponse:
        """Simula il servizio Ollama, mantenendo reale l’adattatore e il percorso MCP.

        Parametri:
            self: client AsyncClient sul quale pytest sostituisce il metodo chat.
            kwargs: argomenti della chiamata Ollama, accettati ma non usati nel copione.
        Restituisce:
            ChatResponse successiva, prima con testo inventato e poi con un tool valido.
            Non chiama il servizio Ollama: il test mantiene reali adattatore, MCP e DB.
        """
        return ChatResponse(message=next(responses), done_reason="stop")

    monkeypatch.setattr(AsyncClient, "chat", fake_chat)

    async def check() -> None:
        """Verifica la risposta dopo il nuovo tentativo richiesto dall’harness.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        model = OllamaModel(load_settings(Path("config.toml")))
        try:
            async with session(db_path) as client:
                harness = Harness(model, client, KEY, logging.getLogger("test"))
                result = await harness.run("Mostrami il mio IBAN")
                assert DEMO_ACCOUNT_IBANS["AC001"] in result.text
                assert "INVENTATO" not in result.text
        finally:
            await model.close()

    asyncio.run(check())


def test_model_can_be_changed_in_toml(tmp_path: Path) -> None:
    """La configurazione seleziona un modello compatibile senza toccare i sorgenti.

    Parametri:
        tmp_path: cartella temporanea pytest per creare file senza toccare quelli del progetto.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """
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
    """Verifica rubrica, nome esatto, conferma e isolamento via MCP.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
        caplog: fixture pytest che cattura i log per verificare il mascheramento dei dati.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Il modello propone la ricerca, mentre il backend restituisce la rubrica locale.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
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
                proposal("preview_transfer", {"beneficiary": "marina riva", "amount": "5001"}),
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
            saved = await second.run("Fai un bonifico di 5001 euro a marina riva")
            assert saved.pending_reference is None
            assert "Saldo insufficiente" in saved.text
            incomplete = await first.run(
                "Effettua un bonifico di 25 euro all’IBAN it000385737473742 Francesco Rossi"
            )
            assert "27 caratteri" in incomplete.text and incomplete.pending_reference is None
            multiple = await first.run(
                "Fai un bonifico di 25 euro a Francesco Rossi o Giulia Bianchi"
            )
            assert multiple.pending_reference is None and "Puoi precisare?" in multiple.text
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
