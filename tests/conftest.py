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
    """Crea un database isolato e ripetibile per ciascun test."""
    path = tmp_path / "demo.sqlite3"
    seed_database(path)
    return path


@asynccontextmanager
async def session(path: Path, customer: str = "CL001") -> AsyncIterator[ClientSession]:
    """Avvia un server effettivo via stdio per il profilo indicato."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bank_chat.backend.mcp_server", "--db", str(path), "--customer", customer],
        env={SECRET_ENV: KEY},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        yield client
