"""Configurazione convalidata e adattatore per il modello Ollama."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from httpx import RequestError
from ollama import AsyncClient, ResponseError
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError


class ModelSettings(BaseModel):
    """Parametri letti dal file TOML all’avvio."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, pattern=r"^\S+$")
    host: HttpUrl
    temperature: float = Field(ge=0, le=2)
    context: int = Field(ge=2048, le=131072)
    max_tokens: int = Field(gt=0, le=8192)
    timeout_seconds: int = Field(ge=1, le=300)
    keep_alive: str = Field(pattern=r"^(?:0|[1-9][0-9]*[smh])$")


def load_settings(path: Path) -> ModelSettings:
    """Legge la sezione del modello e identifica il campo errato.

    Parametri:
        path: percorso del TOML; la sezione model contiene i parametri di Ollama.
    Restituisce:
        ModelSettings validato, pronto per creare l’adattatore.
    Errori:
        ValueError se il file manca, il TOML è errato o i parametri non sono coerenti.
    """
    try:
        with path.open("rb") as file:
            settings = ModelSettings.model_validate(tomllib.load(file).get("model"))
        if settings.max_tokens >= settings.context:
            raise ValueError("max_tokens deve essere minore di context")
        return settings
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) or "[model]" for error in exc.errors())
        raise ValueError(f"Configurazione del modello non valida in {path}: {fields}.") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"Impossibile leggere la configurazione {path}: {exc}.") from exc


@dataclass(frozen=True)
class ModelReply:
    """Proposte di tool e informazioni sull’esecuzione, senza testo libero."""

    calls: list[dict] = field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    truncated: bool = False


class Model(Protocol):
    """Contratto usato dall’harness anche nelle prove con un modello simulato."""

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        """Produce una risposta che può includere proposte di chiamata.

        Parametri:
            messages: messaggi con ruolo e contenuto, inclusi istruzioni e contesto.
            tools: descrizioni e schemi degli strumenti che il modello può proporre.
        Restituisce:
            ModelReply con chiamate proposte, conteggi dei token e stato di troncamento.
        Note:
            È un contratto: l’implementazione concreta deve comunicare con il modello.
            Una proposta non esegue lo strumento e non autorizza scritture.
        """
        ...


class ModelError(RuntimeError):
    """Errore del servizio del modello che può essere mostrato al cliente."""


class OllamaModel:
    """Traduce le risposte Ollama nel contratto dell’harness."""

    def __init__(self, settings: ModelSettings) -> None:
        """Crea il client con indirizzo e timeout configurati.

        Parametri:
            settings: configurazione già validata; stabilisce servizio e timeout.
        Effetti:
            Memorizza le opzioni e prepara il client HTTP. Non genera risposte.
            Non restituisce un valore; il client va chiuso con close().
        """
        self.settings = settings
        self.client = AsyncClient(host=str(settings.host), timeout=settings.timeout_seconds)

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        """Invia un turno con gli strumenti e restituisce la risposta normalizzata.

        Parametri:
            messages: istruzioni, cronologia ammessa e richiesta corrente dell’harness.
            tools: catalogo delle funzioni consentite, con i relativi schemi JSON.
        Restituisce:
            ModelReply con proposte di chiamata e metadati. Scarta il testo libero:
            i dati bancari mostrati al cliente devono provenire dai tool MCP.
        Errori:
            ModelError se Ollama non è raggiungibile, rifiuta la richiesta o manca
            il modello configurato. La funzione non invoca tool e non modifica il DB.
        """
        try:
            response = await self.client.chat(
                model=self.settings.name,
                messages=messages,
                tools=tools,
                stream=False,
                options={
                    "temperature": self.settings.temperature,
                    "num_ctx": self.settings.context,
                    "num_predict": self.settings.max_tokens,
                },
                keep_alive=self.settings.keep_alive,
            )
        except ResponseError as exc:
            if exc.status_code == 404:
                raise ModelError(
                    f"Modello non disponibile. Esegui ollama pull {self.settings.name}."
                ) from exc
            raise ModelError(
                f"Ollama ha rifiutato la richiesta (codice {exc.status_code})."
            ) from exc
        except (ConnectionError, TimeoutError, OSError, RequestError) as exc:
            raise ModelError("Ollama non è raggiungibile. Controlla che sia avviato.") from exc
        return ModelReply(
            calls=[call.model_dump() for call in response.message.tool_calls or []],
            input_tokens=response.prompt_eval_count,
            output_tokens=response.eval_count,
            truncated=response.done_reason == "length",
        )

    async def close(self) -> None:
        """Chiude il client asincrono dopo la sessione.

        Non riceve parametri: usa il client HTTP creato nell’istanza.
        Attende la chiusura delle connessioni e restituisce None.
        """
        await self.client.close()
