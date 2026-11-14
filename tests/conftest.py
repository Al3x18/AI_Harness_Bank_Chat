"""Dataset e trasporto MCP condivisi dalle prove di integrazione."""

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bank_chat.backend.database.seed import seed_database
from bank_chat.backend.mcp_server import SECRET_ENV

# IBAN di esempio con ABI, CAB e numero di conto sintetici.
DEMO_IBAN = "IT83A" + "0" * 22
KEY = "chiave-demo-usata-solo-nei-test"


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Crea un database isolato e ripetibile per ciascun test.

    Parametri:
        tmp_path: cartella temporanea distinta per test, fornita da pytest.
    Restituisce:
        Path del database appena popolato. La fixture evita che le prove modifichino
        il database di lavoro; pytest gestisce la cartella temporanea.
    """
    path = tmp_path / "demo.sqlite3"
    seed_database(path)
    return path


@asynccontextmanager
async def session(path: Path, customer: str = "CL001") -> AsyncIterator[ClientSession]:
    """Avvia un server effettivo via stdio per il profilo indicato.

    Parametri:
        path: database temporaneo da usare nel processo MCP di prova.
        customer: cliente demo da associare al processo, CL001 se omesso.
    Fornisce:
        Nel blocco async with, un ClientSession inizializzato sul protocollo reale.
        All’uscita chiude trasporto e processo. Usa una chiave di conferma solo per i test.
    """
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bank_chat.backend.mcp_server", "--db", str(path), "--customer", customer],
        env={SECRET_ENV: KEY},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        yield client
