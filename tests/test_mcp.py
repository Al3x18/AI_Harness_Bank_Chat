"""Verifica gli schemi e gli effetti dei tool attraverso il protocollo reale."""

import asyncio
import hmac
from pathlib import Path

import pytest
from conftest import DEMO_IBAN, KEY, session

from bank_chat.backend.banking import valid_iban
from bank_chat.backend.database.seed import DEMO_ACCOUNT_IBANS
from bank_chat.backend.database.sqlite import connect
from bank_chat.backend.mcp_server import Result


@pytest.mark.use_case("UC01")
@pytest.mark.use_case("UC02")
def test_profiles_balance_and_recent_movements_are_isolated(db_path: Path) -> None:
    """Intercala le richieste di due clienti contemporaneamente connessi.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Confronta saldo, movimenti e schema di ciascuna sessione.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        async with session(db_path) as base, session(db_path, "CL002") as plus:
            one = await base.call_tool("get_profile", {})
            two = await plus.call_tool("get_profile", {})
            assert one.structuredContent["message"] != two.structuredContent["message"]
            for client, amount in [(base, "1250,00 EUR"), (plus, "5000,00 EUR")]:
                balance = await client.call_tool("get_balance", {})
                assert amount in balance.structuredContent["message"]
            for client, account in [(base, "AC001"), (plus, "AC002")]:
                iban = valid_iban(DEMO_ACCOUNT_IBANS[account])
                result = await client.call_tool("get_account_iban", {})
                assert (
                    result.structuredContent["message"]
                    == f"IBAN del conto •••{account[-3:]}: {iban}"
                )
            rows = await plus.call_tool("list_movements", {"limit": 2})
            assert "-8,00 EUR" in rows.structuredContent["message"]
            assert "5008,00 EUR" in rows.structuredContent["message"]
            catalog = (await base.list_tools()).tools
            assert len(catalog) == 18
            assert all(item.outputSchema is not None for item in catalog)
            for item in catalog:
                hints = item.annotations
                assert hints is not None and hints.openWorldHint is False
                previews = {
                    "preview_transfer",
                    "preview_stock_budget",
                    "preview_stock_quantity",
                    "preview_stock_sale_amount",
                    "preview_stock_sale_quantity",
                }
                changes_state = item.name in previews | {"execute_transfer", "execute_stock_order"}
                assert hints.readOnlyHint is (not changes_state)
                assert hints.destructiveHint is changes_state
                assert hints.idempotentHint is (item.name not in previews)
            balance_tool = next(item for item in catalog if item.name == "get_balance")
            assert not balance_tool.inputSchema["properties"]
            invented = await plus.call_tool("non_esiste", {})
            assert invented.isError

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_order_authorization_and_rechecks(db_path: Path) -> None:
    """Usa due sessioni MCP per verificare firma, isolamento e saldo alla conferma.

    Riceve un database temporaneo già popolato. Registra un solo acquisto e
    rifiuta l'altro dopo una variazione del saldo. Restituisce None.
    """

    async def check() -> None:
        """Apre due sessioni sullo stesso conto e una sul conto Plus del database temporaneo."""
        quantity = {"stock": "AAPL", "shares": 5}

        async def convert(client, arguments: dict, key: str) -> Result:
            """Ottiene un preventivo e tenta la conferma con la chiave indicata."""
            preview = await client.call_tool("preview_stock_quantity", arguments)
            reference = preview.structuredContent["reference"]
            signature = hmac.digest(key.encode(), reference.encode(), "sha256").hex()
            raw = await client.call_tool(
                "execute_stock_order", {"reference": reference, "authorization": signature}
            )
            return Result.model_validate(raw.structuredContent)

        async with (
            session(db_path) as first,
            session(db_path) as second,
            session(db_path, "CL002") as plus,
        ):
            refused = await plus.call_tool(
                "preview_stock_budget", {"stock": "Apple", "budget_eur": "5001"}
            )
            assert "Saldo insufficiente" in refused.structuredContent["message"]
            preview = await first.call_tool("preview_stock_quantity", quantity)
            reference = preview.structuredContent["reference"]
            assert reference
            assert not (await convert(second, quantity, "chiave errata")).ok
            authorization = hmac.digest(KEY.encode(), reference.encode(), "sha256").hex()
            args = {"reference": reference, "authorization": authorization}
            foreign = await plus.call_tool("execute_stock_order", args)
            assert not foreign.structuredContent["ok"]

            booked = await convert(second, quantity, KEY)
            assert booked.ok and "5 azioni" in booked.message
            assert "300,00 EUR" in booked.message
            receipt = await plus.call_tool(
                "list_movements", {"reference": booked.receipt_reference}
            )
            assert not receipt.structuredContent["ok"]

            failed = await first.call_tool("execute_stock_order", args)
            assert not failed.structuredContent["ok"]
            assert "Saldo insufficiente" in failed.structuredContent["message"]
            with connect(db_path) as connection:
                assert connection.execute("SELECT COUNT(*) FROM stock_orders").fetchone()[0] == 1
                assert connection.execute("SELECT COUNT(*) FROM movements").fetchone()[0] == 5

    asyncio.run(check())


@pytest.mark.use_case("UC09")
def test_stock_sales_credit_once_and_recheck_the_position(db_path: Path) -> None:
    """Prova portafoglio, vendite e ricontrollo della posizione nel database temporaneo."""

    async def check() -> None:
        """Apre due processi per il Conto Base e un terzo per il Conto Plus."""
        quantity = {"stock": "UniCredit", "shares": 4}

        async def call(client, tool: str, arguments: dict | None = None) -> Result:
            """Invoca il tool sulla sessione MCP indicata e valida l'esito strutturato."""
            result = await client.call_tool(tool, arguments or {})
            assert not result.isError
            return Result.model_validate(result.structuredContent)

        async def confirm(client, preview: Result, *, key: str = KEY) -> Result:
            """Firma il riferimento del riepilogo con la chiave indicata e tenta la conferma."""
            assert preview.ok and preview.reference
            signature = hmac.digest(key.encode(), preview.reference.encode(), "sha256").hex()
            return await call(
                client,
                "execute_stock_order",
                {"reference": preview.reference, "authorization": signature},
            )

        async with (
            session(db_path) as first,
            session(db_path) as second,
            session(db_path, "CL002") as plus,
        ):
            buy = await call(first, "preview_stock_quantity", quantity | {"shares": 7})
            assert (await confirm(first, buy)).ok
            assert "7 azioni" in (await call(first, "list_stock_positions")).message
            assert "non ci sono azioni" in (await call(plus, "list_stock_positions")).message
            foreign = await call(plus, "preview_stock_sale_quantity", quantity)
            assert not foreign.ok and "Azioni insufficienti" in foreign.message

            amount = await call(
                first, "preview_stock_sale_amount", {"stock": "UniCredit", "value_eur": "100"}
            )
            assert amount.stock_side == "sell" and "2,5 azioni" in amount.message
            assert not (await confirm(plus, amount)).ok
            assert not (await confirm(first, amount, key="errata")).ok
            assert "7 azioni" in (await call(first, "list_stock_positions")).message
            credited = await confirm(first, amount)
            assert credited.ok and "Accredito totale: 100,00 EUR" in credited.message
            assert await confirm(first, amount) == credited
            assert "4,5 azioni" in (await call(first, "list_stock_positions")).message

            over_value = await call(
                first, "preview_stock_sale_amount", {"stock": "UniCredit", "value_eur": "181"}
            )
            assert not over_value.ok and "Valore insufficiente" in over_value.message
            one = await call(first, "preview_stock_sale_quantity", quantity)
            two = await call(second, "preview_stock_sale_quantity", quantity)
            outcomes = await asyncio.gather(confirm(first, one), confirm(second, two))
            assert sum(outcome.ok for outcome in outcomes) == 1
            assert any("Disponibilità variata" in outcome.message for outcome in outcomes)
            assert "0,5 azioni" in (await call(first, "list_stock_positions")).message

            rest = await call(first, "preview_stock_sale_quantity", quantity | {"shares": "0,5"})
            assert (await confirm(first, rest)).ok
            assert "non ci sono azioni" in (await call(first, "list_stock_positions")).message
            assert "1250,00 EUR" in (await call(first, "get_balance")).message
            with connect(db_path) as connection:
                booked = connection.execute(
                    """SELECT quantity_micros, amount_cents FROM stock_orders
                       JOIN movements ON movement_id = movements.id ORDER BY movement_id"""
                ).fetchall()
            assert [tuple(row) for row in booked] == [
                (7_000_000, -28_000),
                (2_500_000, 10_000),
                (4_000_000, 16_000),
                (500_000, 2_000),
            ]

    asyncio.run(check())


@pytest.mark.use_case("UC03")
@pytest.mark.use_case("UC04")
def test_fees_calculation_and_catalogue(db_path: Path) -> None:
    """Verifica che i dati del piano e l’aritmetica provengano dal backend.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Invoca le consultazioni e alcuni parametri non validi.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        async with session(db_path, "CL002") as client:
            for tool, params, text in [
                ("get_atm_fees", {}, "0,50 EUR"),
                ("get_bank_info", {"topic": "assistenza"}, "Catalogo Banca Demo"),
                ("get_exchange_rate", {"base": "EUR", "quote": "USD"}, "1,1 USD"),
                ("convert_currency", {"base": "USD", "quote": "EUR", "amount": "100"}, "90,91 EUR"),
                ("convert_currency", {"base": "EUR", "quote": "GBP", "amount": "100"}, "86,00 GBP"),
                ("convert_currency", {"base": "CHF", "quote": "EUR", "amount": "94"}, "100,00 EUR"),
                ("get_exchange_rate", {"base": "EUR", "quote": "CAD"}, "1,5 CAD"),
                ("get_exchange_rate", {"base": "EUR", "quote": "JPY"}, "Nessun tasso"),
            ]:
                result = await client.call_tool(tool, params)
                assert text in result.structuredContent["message"]
                assert not result.isError
            invalid = await client.call_tool("list_movements", {"limit": 100})
            assert invalid.isError

    asyncio.run(check())


@pytest.mark.use_case("UC05")
@pytest.mark.use_case("UC06")
def test_transfer_requires_correct_key_and_profile(db_path: Path) -> None:
    """Controlla che anteprima, altra sessione e firma estranea siano innocue.

    Parametri:
        db_path: percorso del database temporaneo popolato per il singolo test.
    Esito:
        Restituisce None; pytest segnala un fallimento se un’asserzione non è soddisfatta.
        Le eventuali scritture riguardano solo il database o i file temporanei della prova.
    """

    async def check() -> None:
        """Esegue la scrittura autorizzata e verifica la ricevuta ripetuta.

        Non riceve parametri: usa le fixture e i dati dello scenario esterno.
        Restituisce None; le asserzioni segnalano eventuali risultati diversi da quelli attesi.
        Le sessioni MCP aperte nel contesto vengono chiuse al termine della prova.
        """
        async with session(db_path) as base, session(db_path, "CL002") as plus:
            arguments = {"iban": DEMO_IBAN, "beneficiary": "Mario Rossi", "amount": "50"}
            poor = await plus.call_tool("preview_transfer", arguments | {"amount": "5001"})
            assert "Saldo insufficiente" in poor.structuredContent["message"]
            raw = await base.call_tool("preview_transfer", arguments)
            preview = Result.model_validate(raw.structuredContent)
            assert preview.ok and "51,00 EUR" in preview.message
            before = await base.call_tool("get_balance", {})
            assert "1250,00 EUR" in before.structuredContent["message"]
            reference = preview.reference
            signature = hmac.digest(KEY.encode(), reference.encode(), "sha256").hex()
            bad = await base.call_tool(
                "execute_transfer", {"reference": reference, "authorization": "errata"}
            )
            assert not bad.structuredContent["ok"]
            assert not bad.isError
            parameters = {"reference": reference, "authorization": signature}
            foreign = await plus.call_tool("execute_transfer", parameters)
            assert not foreign.structuredContent["ok"]
            first = await base.call_tool("execute_transfer", parameters)
            repeat = await base.call_tool("execute_transfer", parameters)
            assert first.structuredContent == repeat.structuredContent
            assert first.structuredContent["ok"]
            assert not first.isError and not repeat.isError
            hidden = await plus.call_tool("list_movements", {"reference": reference})
            assert not hidden.structuredContent["ok"]
            after = await base.call_tool("get_balance", {})
            assert "1199,00 EUR" in after.structuredContent["message"]

    asyncio.run(check())


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("preview_transfer", {"iban": DEMO_IBAN, "beneficiary": "Riservato" * 10, "amount": "10"}),
        ("preview_transfer", {"iban": "Riservato" * 10, "beneficiary": "Mario", "amount": "10"}),
        ("execute_transfer", {"reference": "Riservato", "authorization": "FirmaRiservata"}),
        ("list_movements", {"limit": "Riservato"}),
    ],
)
def test_invalid_mcp_parameters_do_not_change_balance(
    db_path: Path, tool: str, arguments: dict
) -> None:
    """Verifica che FastMCP rifiuti i parametri invalidi senza effetti sul saldo.

    Parametri:
        db_path: database temporaneo della prova.
        tool: strumento da invocare con parametri invalidi.
        arguments: dati sintetici che violano i vincoli dello strumento.
    Esito:
        Restituisce None; verifica il flag di errore MCP e il saldo invariato.
        Nessuna chiamata invalida deve modificare il saldo del database temporaneo.
    """

    async def check() -> None:
        """Invoca il tool e confronta il saldo prima e dopo il rifiuto.

        Usa tool, arguments e db_path del test esterno per inviare la proposta invalida.
        Restituisce None dopo aver verificato il flag isError e confrontato i due saldi.
        """
        async with session(db_path) as client:
            before = await client.call_tool("get_balance", {})
            result = await client.call_tool(tool, arguments)
            assert result.isError
            after = await client.call_tool("get_balance", {})
            assert before.structuredContent == after.structuredContent

    asyncio.run(check())
