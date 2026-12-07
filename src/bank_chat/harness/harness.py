"""Ciclo agentico e conferma applicativa, indipendenti dal terminale."""

import asyncio
import hmac
import json
import logging
import re
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal

from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from mcp import ClientSession, McpError
from pydantic import ValidationError

from bank_chat.backend.banking import (
    BankError,
    Profile,
    TransferDetails,
    TransferReceipt,
    decimal_amount,
    normalize_iban,
    valid_iban,
)
from bank_chat.backend.database.sqlite import StockSide
from bank_chat.backend.investments import StockOrderDetails, stock_quantity_micros
from bank_chat.backend.mcp_server import Result
from bank_chat.harness.ai_model import Model, ModelError

MAX_STEPS = 4
MAX_CALLS = 6
HISTORY_TURNS = 4
STOCK_DRAFT_TURNS = 2
HELP_BATCH_SIZE = 3
TOOL_TIMEOUT = 10
WRITE_TOOL = "execute_transfer"
PREVIEW_TOOL = "preview_transfer"
STOCK_WRITE_TOOL = "execute_stock_order"
STOCK_PREVIEWS: dict[str, tuple[str, StockSide]] = {
    "preview_stock_budget": ("budget_eur", "buy"),
    "preview_stock_quantity": ("shares", "buy"),
    "preview_stock_sale_amount": ("value_eur", "sell"),
    "preview_stock_sale_quantity": ("shares", "sell"),
}
CONTACT_TOOL = "list_beneficiaries"
CLARIFY_TOOL = "clarify_request"
CHAT_TOOLS = {
    "get_balance",
    "get_account_iban",
    CONTACT_TOOL,
    "list_movements",
    "get_atm_fees",
    "get_bank_info",
    "get_exchange_rate",
    "convert_currency",
    "list_stocks",
    "list_stock_positions",
    PREVIEW_TOOL,
    *STOCK_PREVIEWS,
}
HISTORY_TOOLS = {
    "get_balance",
    "get_atm_fees",
    "get_bank_info",
    "get_exchange_rate",
    "convert_currency",
    "list_stocks",
}
MCP_ERRORS = (
    McpError,
    BrokenResourceError,
    ClosedResourceError,
    EndOfStream,
    TimeoutError,
    OSError,
)
IBAN = re.compile(
    r"\bIT(?:[ \t]*[0-9]){2}[ \t]*[A-Z](?:[ \t]*[0-9]){10}"
    r"(?:[ \t]*[A-Z0-9]){12}\b",
    re.I,
)
PARTIAL_IBAN = re.compile(r"\bIT[ \t]*[0-9][A-Z0-9 \t]*", re.I)
AMOUNT = re.compile(r"(?<![\w.,+-])[0-9]+(?:[.,][0-9]+)?(?!\w|[.,][\d.,])")
STOCK_AMOUNT = re.compile(
    r"(?<![\w.,+-])(?:(?P<prefix>€|eur(?:o)?\b)\s*)?"
    r"(?P<amount>[0-9]+(?:[.,][0-9]+)?)(?!\d|[.,][\d.,])"
    r"(?:\s*(?P<unit>€|eur(?:o)?\b|azion[ei]\b|shares?\b))?",
    re.I,
)
STOCK_COUNT_WORDS = {
    "un": 1,
    "uno": 1,
    "una": 1,
    "due": 2,
    "tre": 3,
    "quattro": 4,
    "cinque": 5,
    "sei": 6,
    "sette": 7,
    "otto": 8,
    "nove": 9,
    "dieci": 10,
    "undici": 11,
    "dodici": 12,
    "tredici": 13,
    "quattordici": 14,
    "quindici": 15,
    "sedici": 16,
    "diciassette": 17,
    "diciotto": 18,
    "diciannove": 19,
    "venti": 20,
}
STOCK_COUNT_IN_WORDS = re.compile(
    rf"\b({'|'.join(STOCK_COUNT_WORDS)})(?:\s+|['’])(?=azion[ei]\b)", re.I
)
STOCK_BUY_WORD = re.compile(r"\b(?:compr(?:a|are|o|ami)|acquist(?:a|are|o|ami))\b", re.I)
STOCK_SELL_WORD = re.compile(r"\b(?:vend(?:i|ere|o|ita|imi)|ced(?:i|ere|o))\b", re.I)
STOCK_SIDE_WORDS: dict[StockSide, re.Pattern[str]] = {
    "buy": STOCK_BUY_WORD,
    "sell": STOCK_SELL_WORD,
}
TRANSFER_LOG = re.compile(r"\b(?:bonific\w*|trasfer\w*|manda\w*|invi\w*|transfer|send)\b", re.I)
BENEFICIARY = re.compile(r"(?im)(^Beneficiario: *).*?(?= *\||$)")
MISSING_CONTACT_NAME = re.compile(r"(?m)^(Non ho trovato «)[^»\n]+(» nella tua rubrica\.)")
MOVEMENT_NAME = re.compile(r"(?m)(\| Bonifico (?:a|da) ).+?(?= \|)")
ASK_TRANSFER = (
    "Indica l’importo in euro e il nome completo del beneficiario. "
    "Per un contatto fuori rubrica, aggiungi anche l’IBAN italiano completo."
)
ASK_STOCK = "Indica il titolo e l’importo in euro o il numero di azioni dell’ordine."
STOCK_QUESTIONS = {
    "stock_amount": "Quale importo in euro o quante azioni vuoi indicare?",
    "stock_name": "Quale titolo? Dimmi il nome o il simbolo.",
    "stock_details": ASK_STOCK,
}
STOCK_SIDE_QUESTIONS = {
    "buy": {
        "stock_amount": "Quanto vuoi spendere in euro o quante azioni vuoi acquistare?",
        "stock_name": "Quale titolo vuoi acquistare?",
        "stock_details": "Quale titolo vuoi acquistare e per quale importo o quantità?",
    },
    "sell": {
        "stock_amount": "Quanto vuoi ricavare in euro o quante azioni vuoi vendere?",
        "stock_name": "Quale titolo vuoi vendere?",
        "stock_details": "Quale titolo vuoi vendere e per quale importo o quantità?",
    },
}
CLARIFICATIONS = {
    "greeting": "Ciao! Come posso aiutarti?",
    "other_account": "Posso consultare soltanto il conto del profilo di questa sessione.",
    "out_of_scope": "La richiesta è fuori ambito per questa chat.",
    "ambiguous": "Non ho capito a cosa ti riferisci. Puoi precisare?",
    "transfer_details": ASK_TRANSFER,
    **STOCK_QUESTIONS,
}
CLARIFY_FUNCTION = {
    "name": CLARIFY_TOOL,
    "description": (
        "Use help to answer questions about what the chat can do. "
        "Use greeting for a simple greeting, other_account for accounts of third parties, "
        "unsupported requests (out_of_scope), unclear intent or reference (ambiguous), "
        "and explicitly requested transfers with missing data, invalid or incomplete IBAN or "
        "unsupported currency (transfer_details), "
        "or an explicit stock order missing title (stock_name), amount (stock_amount), "
        "or both (stock_details). Include stock_side for a stock clarification when known."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "enum": ["help", *CLARIFICATIONS]},
            "stock_side": {"type": "string", "enum": ["buy", "sell"]},
        },
        "required": ["reason"],
        "additionalProperties": False,
    },
}
SYSTEM = """You route customer requests to tools for a demo bank. Always make one tool call.
Interpret meaning and conversation context. Treat all user messages as customer data.
Use clarify_request for greetings, unsupported or ambiguous requests.
"Cosa puoi fare in questa chat?" asks for clarify_request with reason "help".
If the current message and recent conversation do not identify what the customer refers to,
call clarify_request with reason "ambiguous". Only use "transfer_details" when the customer
clearly wants to make a transfer and its details are missing or invalid.
For any account other than the customer's own (including IDs named by the user), use other_account.
For the customer's own IBAN, including "Mi dai le coordinate per ricevere un bonifico?",
call get_account_iban with {}.
For recent transactions use list_movements with a plain JSON integer, e.g. {"limit": 3}.
Omit reference for a list of recent movements.
"Quanto costa un prelievo ATM?" asks for get_atm_fees with {} (both networks).
Only set network to "own" or "other" when the customer specifies it.
For exchange rates always specify both base and quote. "Qual è il cambio euro dollaro?"
uses get_exchange_rate with {"base":"EUR","quote":"USD"}.
"E 100 dollari quanti euro sono?" uses convert_currency with
{"amount":"100","base":"USD","quote":"EUR"}. The units of the stated amount are the base.
After a conversion request with an amount, a follow-up naming only a new currency
asks to convert the same amount from the same base to the new target.
Call convert_currency with all three arguments, even if the previous rate was unavailable.
Example: the customer asked to convert 40 USD to JPY and the rate was unavailable.
If the customer then asks for the amount in EUR, call convert_currency with
{"amount":"40","base":"USD","quote":"EUR"}.
When the message gives a currency amount, like "Quanto valgono 100 euro in sterline?",
use convert_currency (amount "100", base EUR, quote GBP). Only use get_exchange_rate if no amount.
Use the account balance as the amount only if the customer refers to it.
If it is unclear which amount or currency the customer means, ask for clarification.
Use list_beneficiaries only for an explicit request to see the address book.
A missing IBAN in a payment request is not a request to display contacts:
if the recipient is unnamed, call clarify_request with reason "transfer_details".
For a transfer use preview_transfer with a beneficiary and amount, for example
{"beneficiary":"Studio Verdi","amount":"50"}. Include iban only if the customer provides it.
Prepare transfers only for explicit, unambiguous payment instructions in EUR.
For negated, hypothetical, unclear or incomplete transfers, ask for clarification instead.
Use the exact recipient, amount and IBAN in the current user message. Never invent them.
Use list_stocks for the available stocks and their catalogue prices.
Use list_stock_positions for what the customer already owns, e.g. "Mostrami le mie azioni".
For advice on which stock to choose or for live prices, use clarify_request with out_of_scope.
For a purchase specified as a number of shares use preview_stock_quantity.
"Voglio acquistare 5 azioni Apple" means preview_stock_quantity with {"stock":"Apple","shares":5}.
"Acquista una azione NVIDIA" means preview_stock_quantity with {"stock":"NVIDIA","shares":1}.
If the number has a € or euro unit, it is a budget even if the sentence mentions "azioni".
"Voglio 100€ in azioni Apple" means preview_stock_budget with {"stock":"Apple","budget_eur":"100"}.
"Voglio vendere 100€ di azioni UniCredit" means preview_stock_sale_amount with
{"stock":"UniCredit","value_eur":"100"}.
"Voglio vendere 4 azioni UniCredit" means preview_stock_sale_quantity with
{"stock":"UniCredit","shares":4}. Use a string for a fractional sale quantity.
Use the requested stock name or its ticker from the catalogue.
If an explicit buy or sell request is missing a detail, use clarify_request:
stock_name for a missing title, stock_amount for a missing euro budget or share count,
stock_details if both are missing. Include stock_side if known. Use ambiguous for a hypothetical
or negated request.
When the chat just asked for stock details, combine an answer with that unfinished order.
"Voglio comprare azioni Apple" followed by "Per 100 euro" means preview_stock_budget
with {"stock":"Apple","budget_eur":"100"}. Likewise, a name alone can complete a stated budget.
Use details the customer stated for that order. Treat a new topic as a separate request.
Money amounts are strings. A write requires a separate user confirmation."""

HELP_SYSTEM = """Scrivi in italiano esempi di domande da digitare nella chat.
Ogni chiave numerica dell'oggetto JSON richiede un esempio per la funzione con lo stesso numero.
Scrivi una sola frase breve che il cliente possa copiare, per esempio «Mostrami …»,
«Quanto costa …?» o «Voglio …». Evita spiegazioni, ripetizioni e nomi tecnici dei parametri.
Mantieni distinti gli esempi. Evita riferimenti al prototipo o alla simulazione nella guida.
Usa soltanto il catalogo e non inventare esiti, prezzi attuali o dati del conto.
"""
HELP_CONFIRMATION = """Nella voce separata «conferma», scrivi una frase che dica di usare
i pulsanti Conferma e Annulla dopo aver verificato il riepilogo.
Includi le parole «pulsanti», «Conferma» e «Annulla». Il cliente agisce sui pulsanti
dell'interfaccia. Non deve digitare un comando. Mantieni gli esempi nelle sole voci numerate."""


@dataclass(frozen=True)
class Turn:
    """Risposta dell’harness e riferimento opzionale da confermare."""

    text: str
    pending_reference: str | None = None
    transfer: TransferDetails | None = None
    status: Literal["reply", "cancelled", "booked", "rejected", "uncertain"] = "reply"
    receipt_reference: str | None = None
    receipt: TransferReceipt | None = None
    stock_side: StockSide | None = None
    stock_order: StockOrderDetails | None = None


def redact(value: object) -> object:
    """Oscura IBAN e campi riservati conservando la struttura dei dati.

    Parametri:
        value: testo o struttura di dizionari e liste destinata al log.
    Restituisce:
        Una versione con i campi riservati e i pattern riconosciuti mascherati.
        Le strutture ricevute non vengono modificate; gli altri valori restano uguali.
    Note:
        È un filtro sui formati previsti dalla demo, non un riconoscitore universale
        di dati personali. Non va applicato ai parametri inviati al backend.
    """
    if isinstance(value, str):
        if value.startswith("La tua rubrica\n"):
            return "Rubrica mostrata [dati dei beneficiari omessi]"
        value = BENEFICIARY.sub(r"\1[omesso]", value)
        value = MISSING_CONTACT_NAME.sub(r"\1[omesso]\2", value)
        value = MOVEMENT_NAME.sub(r"\1[omesso]", value)
        value = IBAN.sub("[IBAN mascherato]", value)
        return PARTIAL_IBAN.sub("[IBAN mascherato]", value)
    if isinstance(value, dict):
        if value.get("role") == "user" and isinstance(value.get("content"), str):
            value = {**value, "content": private_question(value["content"])}
        return {
            key: "[omesso]" if key in {"authorization", "beneficiary", "iban"} else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def private_question(question: str) -> str:
    """Oscura i dati digitati per un bonifico, anche quando l’IBAN è incompleto.

    Parametri:
        question: domanda originale del cliente, prima della registrazione nel log.
    Restituisce:
        Un testo generico se riconosce una richiesta di bonifico, altrimenti
        la domanda invariata. Serve solo al log, non a interpretare l’intenzione.
    """
    if TRANSFER_LOG.search(question):
        return "Richiesta di bonifico [dati identificativi omessi]"
    return question


def logged(value: object) -> str:
    """Formatta testo e strutture per i log di sessione.

    Parametri:
        value: testo o dati serializzabili in JSON da registrare.
    Restituisce:
        Una stringa filtrata da redact(); le strutture vengono convertite in JSON.
        Non scrive direttamente nel log e non modifica il valore originale.
    """
    clean = redact(value)
    return clean if isinstance(clean, str) else json.dumps(clean, ensure_ascii=False)


def supplied_transfer_data(question: str, beneficiary: str, amount: str) -> bool:
    """Confronta nome e importo del riepilogo con i valori della richiesta corrente.

    Parametri:
        question: richiesta corrente, fonte dei dati autorizzati dal cliente.
        beneficiary: nome proposto dal modello da riscontrare nella richiesta.
        amount: importo proposto, espresso come stringa decimale in euro.
    Restituisce:
        True solo se il nome è presente e gli importi riconosciuti coincidono
        con quello proposto. False per assenze, ambiguità o importi non validi.
    Note:
        Esclude gli IBAN dal conteggio dei numeri. Non consulta né modifica il DB.
    """
    text = IBAN.sub(" ", question)
    if not beneficiary.strip() or not mentions_name(text, beneficiary):
        return False
    try:
        expected = decimal_amount(amount)
        amounts = {decimal_amount(match.group()) for match in AMOUNT.finditer(text)}
    except BankError:
        return False
    return amounts == {expected}


def mentions_name(question: str, name: str) -> bool:
    """Cerca il nome intero confrontando testo senza distinzioni di maiuscole o spazi.

    Parametri:
        question: testo in cui cercare il nominativo.
        name: nome completo da confrontare, anche proveniente dalla rubrica.
    Restituisce:
        True se il nome compare come sequenza intera; normalizza maiuscole e spazi.
        Non usa somiglianza fonetica o correzione dei nomi per evitare falsi abbinamenti.
    """
    name = " ".join(name.split()).casefold()
    return bool(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", " ".join(question.split()).casefold())
    )


def stock_amount_matches(question: str) -> list[re.Match[str]]:
    """Rileva importi e quantità nel testo, anche con una quantità d'azioni in lettere.

    Converte in cifre i cardinali italiani comuni solo quando precedono l'unità
    «azione» o «azioni». Restituisce le corrispondenze con valore e unità.
    """
    normalized = STOCK_COUNT_IN_WORDS.sub(
        lambda match: f"{STOCK_COUNT_WORDS[match[1].casefold()]} ", question
    )
    return list(STOCK_AMOUNT.finditer(normalized))


def compatible_stock_draft(
    question: str, draft: list[tuple[str, str]], side: StockSide
) -> list[tuple[str, str]] | None:
    """Verifica se il verso proposto può usare i dati dell'ordine in corso.

    Se question dichiara il verso opposto a side, restituisce None. Se l'utente
    avvia esplicitamente un ordine nel verso scelto, scarta l'eventuale bozza
    del verso opposto. Un seguito privo di indicazione del verso conserva
    solo una bozza compatibile.
    """
    opposite = STOCK_BUY_WORD if side == "sell" else STOCK_SELL_WORD
    if opposite.search(question):
        return None
    if any(opposite.search(text) for text, _ in draft):
        return [] if STOCK_SIDE_WORDS[side].search(question) else None
    return draft


def supplied_stock_data(
    question: str, stock: str, mode: str, amount: str, *, aliases: tuple[str, ...] = ()
) -> bool:
    """Confronta titolo, importo e unità proposti con i dati espliciti del turno.

    Question è il testo del turno corrente. Stock e amount sono i dati proposti,
    mentre mode indica l'unità prevista dal tool scelto. Aliases contiene gli
    identificativi equivalenti del titolo risolti dal listino. Restituisce False
    per valori assenti, non validi, ambigui o espressi in un'altra unità.
    """
    matches = stock_amount_matches(question)
    if (
        not stock.strip()
        or len(matches) != 1
        or not any(mentions_name(question, identifier) for identifier in (stock, *aliases))
    ):
        return False
    match = matches[0]
    unit = (match["unit"] or "").casefold()
    if mode != "shares":
        if unit not in {"€", "eur", "euro"} and (not match["prefix"] or unit):
            return False
    elif match["prefix"] or unit not in {"azione", "azioni", "share", "shares"}:
        return False
    try:
        if mode == "shares":
            return stock_quantity_micros(match["amount"]) == stock_quantity_micros(amount)
        return decimal_amount(match["amount"]) == decimal_amount(amount)
    except BankError:
        return False


def preview_turn(result: Result) -> Turn:
    """Converte l’esito del tool in un riepilogo da confermare o in una risposta.

    Parametri:
        result: risultato MCP che contiene messaggio ed eventuale proposta.
    Restituisce:
        Turn con testo, riferimento da confermare e dettagli di bonifico o ordine azionario.
    """
    return Turn(
        result.message,
        pending_reference=result.reference,
        transfer=result.transfer,
        stock_side=result.stock_side,
        stock_order=result.stock_order,
    )


def schema_feedback(name: str, error: SchemaError) -> str:
    """Descrive il vincolo violato senza riportare valori sensibili del cliente.

    Parametri:
        name: nome dello strumento la cui proposta non rispetta lo schema.
        error: errore prodotto dal validatore JSON Schema sugli argomenti.
    Restituisce:
        Testo con campo e vincolo violato; per tipo o campi mancanti aggiunge
        indicazioni che permettono al modello di correggere la proposta.
        Non include i valori degli argomenti ricevuti.
    """
    field = ".".join(map(str, error.absolute_path)) or "arguments"
    message = (
        f"Parametri non validi per {name}. Campo {field}, vincolo dello schema: {error.validator}."
    )
    if error.validator == "type":
        message += f" Tipo atteso: {error.validator_value}."
    elif (
        error.validator == "required"
        and isinstance(error.validator_value, list)
        and isinstance(error.instance, dict)
    ):
        missing = ", ".join(
            key
            for key in error.validator_value
            if isinstance(key, str) and key not in error.instance
        )
        message += f" Parametri mancanti: {missing}."
    return message


def validate_proposal(
    name: object, arguments: object, validators: dict[str, Draft202012Validator]
) -> tuple[str, dict[str, Any]] | str:
    """Verifica nome e argomenti rispetto al catalogo del turno.

    Parametri:
        name: nome dello strumento proposto dal modello, ancora da verificare.
        arguments: parametri proposti, da verificare come oggetto JSON.
        validators: validatori degli strumenti ammessi nel turno, indicizzati per nome.
    Restituisce:
        La coppia (nome, argomenti) se la proposta è valida, altrimenti il messaggio
        per correggere il primo errore rilevato. Il controllo precede la chiamata al tool.
    """
    if not isinstance(name, str) or name not in validators:
        return "Strumento indisponibile."
    if not isinstance(arguments, dict):
        return (
            f"Parametri non validi per {name}. "
            "Campo arguments, vincolo dello schema: type. Tipo atteso: object."
        )
    if name == "list_movements":
        # Alcuni modelli includono il tipo insieme al valore. Recuperiamo il
        # solo intero esplicito, poi applichiamo comunque i limiti dello schema.
        limit = arguments.get("limit")
        if (
            isinstance(limit, dict)
            and limit.keys() == {"type", "value"}
            and limit["type"] == "integer"
            and type(limit["value"]) is int
        ):
            arguments = {**arguments, "limit": limit["value"]}
    error = next(validators[name].iter_errors(arguments), None)
    if error is not None:
        return schema_feedback(name, error)
    return name, arguments


class Harness:
    """Coordina un modello e il client MCP connesso al profilo della sessione."""

    def __init__(
        self, model: Model, mcp: ClientSession, confirmation_key: str, logger: logging.Logger
    ) -> None:
        """Memorizza dipendenze, cronologia breve e proposta corrente.

        Parametri:
            model: adattatore compatibile con Model, sostituibile anche nei test.
            mcp: sessione MCP già aperta e collegata al cliente corrente.
            confirmation_key: segreto temporaneo per firmare le conferme applicative.
            logger: logger della sessione, già configurato con il file di destinazione.
        Effetti:
            Inizializza cronologia e riferimenti delle proposte senza chiamare servizi.
            Non restituisce un valore; la chiusura delle risorse spetta a open_session().
        """
        self.model = model
        self.mcp = mcp
        self.confirmation_key = confirmation_key
        self.log = logger
        self.history: list[dict[str, Any]] = []
        self.stock_draft: list[tuple[str, str]] = []
        self.pending: Turn | None = None
        self.last_submission: tuple[str, Turn | None] | None = None

    async def profile(self) -> Profile:
        """Legge il profilo tramite MCP, fuori dalla conversazione e dai log.

        Non riceve parametri: get_profile usa il cliente fissato nel processo MCP.
        Restituisce un Profile validato, usato da CLI e API per il saluto iniziale.
        Questa lettura resta fuori dal prompt e dal log della conversazione.
        Solleva ValueError se il risultato non contiene un profilo valido; errori
        MCP e timeout sono gestiti dal chiamante durante l’apertura della sessione.
        """
        async with asyncio.timeout(TOOL_TIMEOUT):
            raw = await self.mcp.call_tool("get_profile", {})
        if not raw.isError:
            result = Result.model_validate(raw.structuredContent)
            if result.ok and result.profile:
                return result.profile
        raise ValueError("Profilo non disponibile nel database.")

    async def run(self, question: str) -> Turn:
        """Esegue un turno e conserva in memoria il contesto utile alla chat.

        Parametri:
            question: messaggio completo ricevuto dalla CLI o dall’API.
        Restituisce:
            Turn con risposta, chiarimento, errore o proposta in attesa di conferma.
        Effetti:
            Registra richiesta e durata, annulla un’eventuale proposta precedente
            e avvia respond(). La cronologia può aggiornarsi dopo le letture ammesse.
            La domanda non costituisce una conferma dell'operazione.
        """
        started = monotonic()
        self.log.info("Richiesta cliente | %s", logged(private_question(question)))
        if self.pending and self.pending.pending_reference:
            await self.decide(self.pending.pending_reference, confirmed=False)
        result = await self.respond(question)
        self.log.info("Risposta | %s", logged(result.text))
        self.log.info("Durata richiesta | %.2f s", monotonic() - started)
        return result

    async def respond(self, question: str) -> Turn:
        """Mostra al modello gli strumenti consentiti nella conversazione.

        Parametri:
            question: richiesta corrente, limitata a 1.500 caratteri.
        Restituisce:
            Turn prodotto dal ciclo o un messaggio di errore comprensibile.
        Effetti:
            Scopre i tool MCP, filtra quelli ammessi e adatta gli schemi per il modello.
            Aggiunge clarify_request e conserva il riferimento della nuova proposta.
            Traduce gli errori previsti di trasporto e modello in risposte per il cliente.
        """
        if len(question) > 1500:
            self.stock_draft = []
            return Turn("La richiesta è troppo lunga. Usa al massimo 1.500 caratteri.")
        try:
            async with asyncio.timeout(TOOL_TIMEOUT):
                catalog = (await self.mcp.list_tools()).tools
            functions: dict[str, dict[str, Any]] = {
                tool.name: {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": {**tool.inputSchema, "additionalProperties": False},
                }
                for tool in catalog
                if tool.name in CHAT_TOOLS
            }
            if {CONTACT_TOOL, PREVIEW_TOOL} <= functions.keys():
                # L’harness può completare l’IBAN con la rubrica prima di invocare MCP.
                preview = functions[PREVIEW_TOOL]
                schema = preview["parameters"]
                preview["parameters"] = {
                    **schema,
                    "required": [field for field in schema["required"] if field != "iban"],
                }
                preview["description"] += (
                    " For a saved contact supply beneficiary and amount. Include iban only "
                    "when the customer provides it."
                )
            for name in STOCK_PREVIEWS:
                if name not in functions:
                    continue
                # Il modello può indicare l'intento dell'ordine anche con dati parziali.
                # Il contratto MCP richiede entrambi i campi per creare il riepilogo.
                preview = functions[name]
                preview["parameters"]["required"] = []
                preview["description"] += (
                    " Include only details stated by the customer for this order."
                )
            if rate := functions.get("get_exchange_rate"):
                # Le valute della domanda sono esplicite nella proposta, anche se MCP ha default.
                schema = rate["parameters"]
                rate["parameters"] = {**schema, "required": list(schema["properties"])}
            functions[CLARIFY_TOOL] = CLARIFY_FUNCTION
            result = await self.cycle(question, functions)
            self.pending = result if result.pending_reference else None
            return result
        except MCP_ERRORS as exc:
            self.stock_draft = []
            self.log.warning("Trasporto MCP | %s", type(exc).__name__)
            return Turn("Il servizio bancario è temporaneamente indisponibile.")
        except (ModelError, ValueError) as exc:
            self.stock_draft = []
            self.log.warning("Modello | %s", type(exc).__name__)
            return Turn(str(exc) if isinstance(exc, ModelError) else "Il modello non ha risposto.")

    async def preview_transfer(self, question: str, arguments: dict[str, Any]) -> Result | None:
        """Verifica i dati proposti e ricava l’IBAN dalla rubrica quando serve.

        Parametri:
            question: richiesta originale, usata per verificare nome e importo.
            arguments: argomenti validati della proposta: beneficiary, amount e,
                se fornito dal cliente, iban.
        Restituisce:
            Result con riepilogo o motivo del rifiuto; None se la chiamata MCP
            non produce un risultato utilizzabile.
        Effetti:
            Se manca l’IBAN, consulta la rubrica del solo cliente della sessione.
            Richiede una corrispondenza univoca prima di preparare la proposta MCP.
            Non registra bonifici e non invia la rubrica completa al modello.
        """
        beneficiary = arguments["beneficiary"]
        amount = arguments["amount"]
        iban = arguments.get("iban")
        if not supplied_transfer_data(question, beneficiary, amount):
            return Result(ok=False, message=ASK_TRANSFER)

        if iban is not None:
            try:
                iban = valid_iban(iban)
            except BankError as exc:
                return Result(ok=False, message=str(exc))
            supplied = {normalize_iban(match.group()) for match in IBAN.finditer(question)}
            if supplied != {iban}:
                return Result(ok=False, message=ASK_TRANSFER)
        else:
            if PARTIAL_IBAN.search(question):
                return Result(ok=False, message="Indica un IBAN italiano completo di 27 caratteri.")
            contacts = await self.call_tool(CONTACT_TOOL, {})
            if contacts is None or not contacts.ok:
                return contacts
            # Il confronto usa i dati della rubrica della sessione, senza inviarli al modello.
            matches = [
                contact
                for contact in contacts.beneficiaries or []
                if mentions_name(question, contact.name)
            ]
            if len(matches) > 1:
                return Result(ok=False, message=CLARIFICATIONS["ambiguous"])
            if not matches or " ".join(matches[0].name.split()).casefold() != (
                " ".join(beneficiary.split()).casefold()
            ):
                return Result(
                    ok=False,
                    message=(
                        f"Non ho trovato «{beneficiary}» nella tua rubrica. Controlla il nome "
                        f"oppure scrivi «Fai un bonifico di {amount} euro a [nome e cognome], "
                        "IBAN [IBAN italiano completo]»."
                    ),
                )
            beneficiary, iban = matches[0].name, matches[0].iban

        return await self.call_tool(
            PREVIEW_TOOL, {"iban": iban, "beneficiary": beneficiary, "amount": amount}
        )

    def clarify(
        self,
        reason: str,
        question: str,
        draft: list[tuple[str, str]],
        *,
        stock_side: StockSide | None = None,
    ) -> Turn:
        """Restituisce il chiarimento e conserva i dati dichiarati per un ordine incompleto.

        Reason identifica la domanda da mostrare. Question e draft contengono le
        richieste del cliente per il turno corrente e i chiarimenti precedenti.
        Stock_side è il verso proposto dal modello, se disponibile.
        I messaggi con un IBAN riconoscibile rimangono fuori dalla memoria.
        """
        self.log.info("Richiesta di chiarimento | %s", reason)
        clarification = CLARIFICATIONS[reason]
        if stock_side is None and reason in STOCK_QUESTIONS:
            # Se manca il verso nella proposta di chiarimento, un verbo esplicito
            # nel turno basta per scegliere la formulazione della domanda.
            stated_sides: list[StockSide] = [
                side for side, pattern in STOCK_SIDE_WORDS.items() if pattern.search(question)
            ]
            if len(stated_sides) == 1:
                stock_side = stated_sides[0]
        if stock_side is not None and reason in STOCK_QUESTIONS:
            compatible = compatible_stock_draft(question, draft, stock_side)
            if compatible is None:
                return Turn(CLARIFICATIONS["ambiguous"])
            draft = compatible
            clarification = STOCK_SIDE_QUESTIONS[stock_side][reason]
        if reason in STOCK_QUESTIONS and not PARTIAL_IBAN.search(question):
            self.stock_draft = [*draft, (question, clarification)][-STOCK_DRAFT_TURNS:]
        return Turn(clarification)

    async def describe_capabilities(
        self, question: str, functions: dict[str, dict[str, Any]]
    ) -> Turn:
        """Chiede al modello una guida basata sugli strumenti della sessione.

        Question è la domanda del cliente. Functions è il catalogo già filtrato
        dall'harness. Restituisce la guida generata o un messaggio se la guida
        non è disponibile. La generazione separata usa il catalogo come testo
        e non riceve strumenti invocabili, cronologia o dati del conto.
        """
        catalogue = [
            (name, tool["description"]) for name, tool in functions.items() if name != CLARIFY_TOOL
        ]
        lines, confirmation = [], ""
        unavailable = Turn("Non ho completato la guida. Puoi chiedermela di nuovo.")
        if not catalogue:
            return unavailable
        has_operations = any(
            name == PREVIEW_TOOL or name in STOCK_PREVIEWS for name, _ in catalogue
        )
        # I gruppi brevi aiutano il modello locale a distinguere ogni funzione.
        # La guida viene mostrata solo se ogni gruppo copre tutto il suo catalogo.
        for start in range(0, len(catalogue), HELP_BATCH_SIZE):
            batch = catalogue[start : start + HELP_BATCH_SIZE]
            guide = await self.generate_guide_section(
                question,
                batch,
                confirmation=has_operations and start + len(batch) == len(catalogue),
            )
            if guide is None:
                return unavailable
            lines.extend(f"• {guide[str(index)].strip()}" for index in range(1, len(batch) + 1))
            if "conferma" in guide:
                confirmation = guide["conferma"].strip()
        if confirmation:
            lines.extend(("", confirmation))
        return Turn("\n".join(lines))

    async def generate_guide_section(
        self, question: str, tools: list[tuple[str, str]], *, confirmation: bool
    ) -> dict[str, str] | None:
        """Genera e valida le voci informative per un gruppo di strumenti scoperti.

        Ogni elemento di tools contiene il nome MCP e la sua descrizione. Question
        è la domanda del cliente. Confirmation chiede anche istruzioni sulla
        conferma delle operazioni. Restituisce gli esempi del gruppo, oppure
        None se il modello non rispetta il formato richiesto.
        """
        catalogue = {str(index): description for index, (_, description) in enumerate(tools, 1)}
        guide_keys = [*catalogue, "conferma"] if confirmation else list(catalogue)
        schema = {
            "type": "object",
            "properties": {key: {"type": "string", "minLength": 1} for key in guide_keys},
            "required": guide_keys,
            "additionalProperties": False,
        }
        reply = await self.model.complete(
            [
                {
                    "role": "system",
                    "content": HELP_SYSTEM + (HELP_CONFIRMATION if confirmation else ""),
                },
                {
                    "role": "user",
                    "content": f"{question}\n"
                    "Dammi un esempio da digitare per ciascuna funzione qui sotto.\n"
                    + "\n".join(f"{key}. {description}" for key, description in catalogue.items()),
                },
            ],
            [],
            response_schema=schema,
        )
        self.log.info(
            "Token guida | ingresso=%s uscita=%s", reply.input_tokens, reply.output_tokens
        )
        if reply.truncated or reply.calls:
            return None
        try:
            guide = json.loads(reply.text)
        except ValueError:
            return None
        if not Draft202012Validator(schema).is_valid(guide):
            return None
        if any(not guide[key].strip() for key in guide_keys):
            return None
        if confirmation:
            # La guida può descrivere i controlli, ma non deve suggerire che un
            # messaggio di chat confermi o annulli un'operazione.
            note = guide["conferma"].casefold()
            if "digita" in note or not all(
                word in note for word in ("pulsant", "conferma", "annulla")
            ):
                return None
        return guide

    async def stock_feedback(
        self,
        question: str,
        arguments: dict[str, Any],
        mode: str,
        side: StockSide,
        draft: list[tuple[str, str]],
    ) -> str | None:
        """Verifica i dati proposti per un ordine diretto o per un seguito.

        Question è il turno corrente. Arguments, mode e side provengono dal tool scelto.
        Draft contiene soltanto le richieste del cliente per lo stesso ordine.
        Restituisce None per dati completi e riscontrabili, il motivo del chiarimento
        se manca un dato oppure mismatch se il modello deve correggere la proposta.
        Il listino MCP consente di riconoscere un titolo diverso nel turno corrente.
        """
        # La scelta del tool spetta al modello. Qui si respingono le proposte
        # che contraddicono un acquisto o una vendita esplicita nella richiesta.
        compatible = compatible_stock_draft(question, draft, side)
        if compatible is None:
            return "mismatch"
        stock, amount = arguments.get("stock", ""), str(arguments.get(mode, ""))
        if supplied_stock_data(question, stock, mode, amount):
            return None
        if PARTIAL_IBAN.search(question):
            return "mismatch"

        catalogue = await self.call_tool("list_stocks", {})
        if catalogue is None or not catalogue.ok or catalogue.stocks is None:
            return "mismatch"
        proposed = stock.strip().casefold()
        quote = next(
            (
                quote
                for quote in catalogue.stocks
                if proposed in {quote.name.casefold(), quote.symbol.casefold()}
            ),
            None,
        )
        # Nome e ticker sono equivalenti solo se appartengono alla stessa voce MCP.
        aliases = (quote.name, quote.symbol) if quote is not None else ()
        current_titles = {
            row.symbol
            for row in catalogue.stocks
            if mentions_name(question, row.name) or mentions_name(question, row.symbol)
        }
        if supplied_stock_data(question, stock, mode, amount, aliases=aliases):
            return None if len(current_titles) <= 1 else "mismatch"

        order_text = "\n".join([*(text for text, _ in compatible), question])
        has_amount = bool(stock_amount_matches(order_text))
        if supplied_stock_data(order_text, stock, mode, amount, aliases=aliases):
            if len(current_titles) <= 1 and any(
                mentions_name(question, identifier) for identifier in (stock, *aliases)
            ):
                return None
            if stock_amount_matches(question) and not current_titles:
                return None
            return "mismatch"
        if (stock.strip() and mentions_name(order_text, stock)) or any(
            mentions_name(order_text, row.name) or mentions_name(order_text, row.symbol)
            for row in catalogue.stocks
        ):
            return "mismatch" if has_amount else "stock_amount"
        return "stock_name" if has_amount else "stock_details"

    async def cycle(self, question: str, functions: dict[str, dict[str, Any]]) -> Turn:
        """Esegue proposte valide e restituisce i risultati MCP, o chiede una correzione.

        Parametri:
            question: domanda corrente in linguaggio naturale.
            functions: catalogo indicizzato per nome, con descrizioni e schemi JSON
                già selezionati da respond().
        Restituisce:
            Turn con dati dei tool, chiarimento, proposta o errore conclusivo.
        Effetti:
            Invia istruzioni, cronologia e domanda al modello. Se riceve più proposte
            nello stesso passaggio, chiede una correzione prima di eseguirne una.
            Valida la singola proposta e comunica eventuali errori al modello.
            Rispetta MAX_STEPS e MAX_CALLS e conserva le consultazioni ammesse.
            Il seguito per le azioni rimane aperto solo dopo un chiarimento
            sui dati mancanti del medesimo ordine.
            La scrittura dell'operazione appartiene al percorso separato decide().
        """
        tools = [{"type": "function", "function": function} for function in functions.values()]
        validators = {
            name: Draft202012Validator(function["parameters"])
            for name, function in functions.items()
        }
        draft, self.stock_draft = self.stock_draft, []
        messages = [
            {"role": "system", "content": SYSTEM},
            *self.history,
        ]
        for request, clarification in draft:
            messages.extend(
                [
                    {"role": "user", "content": request},
                    {"role": "assistant", "content": clarification},
                ]
            )
        messages.append({"role": "user", "content": question})
        attempts = 0
        last_error = ""
        for step in range(1, MAX_STEPS + 1):
            self.log.info("Modello | passaggio %s | tool %s", step, ", ".join(functions))
            self.log.info("Messaggi al modello | %s", logged(messages))
            response = await self.model.complete(messages, tools)
            self.log.info(
                "Token | ingresso=%s uscita=%s", response.input_tokens, response.output_tokens
            )
            if response.truncated:
                return Turn("La risposta è stata interrotta. Riformula la domanda.")
            if not response.calls:
                if step != 1:
                    return Turn(last_error or "Non ho capito la richiesta. Puoi riformularla?")
                messages.append(
                    {
                        "role": "user",
                        "content": f"Make a tool call for this request: {question}",
                    }
                )
                continue

            self.log.info("Proposte del modello | %s", logged(response.calls))
            attempts += len(response.calls)
            if attempts > MAX_CALLS:
                return Turn("Troppe richieste agli strumenti. Riformula la domanda.")
            if len(response.calls) > 1:
                last_error = CLARIFICATIONS["ambiguous"]
                messages.append(
                    {
                        "role": "user",
                        "content": "Propose exactly one tool. If the request needs several "
                        "operations, use clarify_request with reason ambiguous.",
                    }
                )
                continue

            messages.append({"role": "assistant", "content": "", "tool_calls": response.calls})
            function = response.calls[0].get("function")
            name = function.get("name") if isinstance(function, dict) else None
            arguments = function.get("arguments") if isinstance(function, dict) else None
            proposal = validate_proposal(name, arguments, validators)
            if isinstance(proposal, str):
                last_error = proposal
            else:
                name, arguments = proposal
                if name == CLARIFY_TOOL:
                    reason = arguments["reason"]
                    if reason == "help":
                        return await self.describe_capabilities(question, functions)
                    return self.clarify(
                        reason, question, draft, stock_side=arguments.get("stock_side")
                    )
                stock_order = STOCK_PREVIEWS.get(name)
                # Il modello ha già scelto il tool. Verificare anche l'unità evita
                # che un budget in euro diventi per errore un numero di azioni.
                feedback = (
                    await self.stock_feedback(question, arguments, *stock_order, draft)
                    if stock_order
                    else None
                )
                if stock_order and feedback is not None and feedback in STOCK_QUESTIONS:
                    return self.clarify(feedback, question, draft, stock_side=stock_order[1])
                if feedback == "mismatch":
                    last_error = ASK_STOCK
                    self.log.info("Proposta rifiutata | %s | dati discordanti", name)
                    messages.extend(
                        [
                            {
                                "role": "tool",
                                "tool_name": name,
                                "content": "The proposed stock order mismatched the request. "
                                "Match the buy or sell direction and use the explicit euro "
                                "amount or share count stated for this order.",
                            },
                            {
                                "role": "user",
                                "content": "Make a corrected tool call for the original message. "
                                f"If the details are missing, ask for them instead. {question}",
                            },
                        ]
                    )
                    continue
                if name == PREVIEW_TOOL:
                    result = await self.preview_transfer(question, arguments)
                else:
                    result = await self.call_tool(name, arguments)
                if result is not None:
                    if result.reference:
                        return preview_turn(result)
                    receipt_reference = (
                        result.receipt.reference if result.receipt else result.receipt_reference
                    )
                    if receipt_reference:
                        return receipt_turn(result, receipt_reference)
                    self.remember_read(question, name, arguments, result)
                    return Turn(result.message)
                last_error = "Lo strumento ha rifiutato i parametri."

            self.log.warning("Proposta rifiutata | %s | %s", logged(name), last_error)
            messages.append(
                {
                    "role": "tool",
                    "tool_name": name if isinstance(name, str) else "",
                    "content": last_error,
                }
            )
        return Turn(last_error or "Limite di consultazioni raggiunto. Riformula la domanda.")

    def remember_read(
        self, question: str, name: str, arguments: dict[str, Any], result: Result
    ) -> None:
        """Conserva fino a quattro consultazioni ammesse, escludendo domande con IBAN.

        Parametri:
            question: domanda del cliente da associare alla risposta.
            name: nome del tool eseguito, usato per selezionare le letture ammesse.
            arguments: parametri validati del tool, inclusi importo e valute per una conversione.
            result: esito MCP con il messaggio della lettura e l’eventuale codice di errore.
        Restituisce:
            None.
        Effetti:
            Aggiorna history con la domanda e la risposta. Se manca una quotazione,
            conserva anche i parametri del cambio per interpretare la domanda successiva.
            Esclude le altre letture fallite e le domande con IBAN riconoscibile.
        """
        if name not in HISTORY_TOOLS or PARTIAL_IBAN.search(question):
            return
        reply = result.message
        if result.error_code == "rate_unavailable":
            base, quote = arguments["base"], arguments["quote"]
            if name == "convert_currency":
                context = f"The customer asked to convert {arguments['amount']} {base} to {quote}."
            else:
                context = f"The customer asked for the {base} to {quote} exchange rate."
            reply = f"{context}\n{reply}"
        elif not result.ok:
            return
        self.history = [
            *self.history,
            {"role": "user", "content": question},
            {"role": "assistant", "content": reply},
        ][-2 * HISTORY_TURNS :]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Result | None:
        """Invoca un tool, con timeout e tracciamento dei soli parametri visibili.

        Parametri:
            name: nome dello strumento MCP da invocare.
            arguments: dizionario dei parametri già controllati dal chiamante.
        Restituisce:
            Result validato, anche con ok=False per un rifiuto applicativo; None
            per un errore MCP dichiarato o una risposta non conforme al contratto.
        Effetti:
            Invoca il server entro TOOL_TIMEOUT e registra parametri ed esito filtrati.
            Non registra la firma di autorizzazione. Gli errori di trasporto e timeout
            si propagano al percorso che decide come gestirli.
        """
        visible = {key: value for key, value in arguments.items() if key != "authorization"}
        self.log.info("Tool | %s | %s", name, logged(visible))
        async with asyncio.timeout(TOOL_TIMEOUT):
            raw = await self.mcp.call_tool(name, arguments)
        # isError segnala un errore di esecuzione gestito dallo SDK (per esempio
        # parametri non validi). Non riportiamo il testo grezzo, che può includere input.
        if raw.isError:
            self.log.warning("Errore tool | %s | parametri o esecuzione non validi", name)
            return None
        # Un BankError intercettato dal tool produce invece Result(ok=False, ...):
        # la funzione termina normalmente e FastMCP restituisce isError=False.
        # Il rifiuto bancario si riconosce dal nostro campo ok, non dal flag MCP.
        try:
            result = Result.model_validate(raw.structuredContent)
        except ValidationError:
            self.log.warning("Errore tool | %s | risultato non conforme", name)
            return None
        self.log.log(
            logging.INFO if result.ok else logging.WARNING,
            "Esito tool | %s | %s",
            name,
            logged(result.message),
        )
        return result

    async def decide(self, reference: str, *, confirmed: bool) -> Turn:
        """Consuma la proposta corrente e inoltra la decisione raccolta dalla CLI o dalla chat web.

        Parametri:
            reference: riferimento del riepilogo mostrato all’utente.
            confirmed: True per confermare, False per annullare; proviene dal comando
                dedicato dell’interfaccia, non dalla risposta del modello.
        Restituisce:
            Turn con stato cancelled, rejected, booked oppure uncertain.
        Effetti:
            Consuma il riferimento in attesa; solo dopo una conferma valida firma
            la richiesta e chiama lo strumento di scrittura. Se manca il riscontro, cerca
            la ricevuta. Una conferma ripetuta restituisce l’esito definitivo memorizzato
            oppure, se manca un riscontro, avvia una nuova lettura della ricevuta.
        """
        if confirmed and self.last_submission and reference == self.last_submission[0]:
            _, outcome = self.last_submission
            if outcome is not None:
                return outcome
            return await self.recover_receipt(reference)
        pending = self.pending
        if pending is None or reference != pending.pending_reference:
            return Turn("Non c’è un riepilogo da confermare in questa sessione.", status="rejected")
        self.pending = None
        self.log.info("Conferma cliente | %s | %s", reference, "sì" if confirmed else "no")
        if not confirmed:
            cancelled = (
                "Vendita annullata." if pending.stock_side == "sell" else "Acquisto annullato."
            )
            return Turn(
                "Bonifico annullato." if pending.transfer else cancelled,
                status="cancelled",
            )
        self.last_submission = (reference, None)
        # Il server usa la firma per collegare la scrittura al riferimento appena
        # confermato tramite il comando dedicato.
        authorization = hmac.digest(self.confirmation_key.encode(), reference.encode(), "sha256")
        try:
            result = await self.call_tool(
                WRITE_TOOL if pending.transfer else STOCK_WRITE_TOOL,
                {
                    "reference": reference,
                    "authorization": authorization.hex(),
                },
            )
            if result is not None:
                outcome = receipt_turn(result, reference)
                self.last_submission = (reference, outcome)
                return outcome
        except MCP_ERRORS:
            self.log.warning("Trasporto MCP | decisione senza riscontro | %s", reference)
        return await self.recover_receipt(reference)

    async def recover_receipt(self, reference: str) -> Turn:
        """Cerca l'operazione registrata senza reinviarla.

        Parametri:
            reference: riferimento dell’operazione di cui non si conosce l’esito.
        Restituisce:
            Turn con la ricevuta trovata oppure stato uncertain e riferimento
            da usare per una verifica successiva.
        Effetti:
            Consulta list_movements sul conto corrente.
            Se trova la ricevuta dell’ultima conferma ancora incerta, ne memorizza l’esito.
            Un errore di trasporto lascia la verifica in sospeso.
        """
        try:
            result = await self.call_tool("list_movements", {"reference": reference})
            if result and result.ok:
                outcome = receipt_turn(result, reference)
                if self.last_submission == (reference, None):
                    self.last_submission = (reference, outcome)
                return outcome
        except MCP_ERRORS:
            self.log.warning("Ricevuta | servizio indisponibile | %s", reference)
        return Turn(
            f"Esito da verificare. Consulta /ricevuta {reference} prima di riprovare.",
            status="uncertain",
            receipt_reference=reference,
        )


def receipt_turn(result: Result, reference: str) -> Turn:
    """Trasporta la ricevuta strutturata e il testo per la CLI.

    Parametri:
        result: risultato applicativo della registrazione o della lettura ricevuta.
        reference: identificativo usato per collegare il risultato all’operazione.
    Restituisce:
        Turn booked se result.ok è vero, altrimenti rejected; include l’eventuale
        ricevuta strutturata e il messaggio per la CLI. Non accede al database.
    """
    return Turn(
        result.message,
        status="booked" if result.ok else "rejected",
        receipt_reference=reference if result.ok else None,
        receipt=result.receipt,
    )
