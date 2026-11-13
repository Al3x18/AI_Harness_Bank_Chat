# Guida allo studio del codice di AI Harness Bank Chat

La guida descrive i sorgenti in `src/bank_chat/` al commit `48c4275`. Il progetto simula un assistente di home banking per due profili sintetici. Il cliente può consultare saldo, movimenti, rubrica, condizioni della banca e cambi, oppure preparare e confermare un bonifico simulato. Gli esempi con saldi iniziali si riferiscono a un database appena generato.

L’API Python rientra nella guida perché è in `src`. La cartella `frontend/`, con React e CLI, è fuori dal perimetro. I due punti d’ingresso vengono citati dove serve a capire chi invoca il codice Python.

## Indice

1. [Architettura e ordine di lettura](#architettura)
2. [Avvio della sessione e log](#sessione)
3. [Configurazione e adattatore Ollama](#modello)
4. [Harness e ciclo agentico](#harness)
5. [Server FastMCP e catalogo](#mcp)
6. [Classi e regole bancarie](#banking)
7. [Schema SQLite e query](#database)
8. [Generazione e aggiornamento del database](#seed)
9. [API HTTP e sessioni web](#api)
10. [Tre flussi seguiti dall’inizio alla fine](#flussi)
11. [Leggere i log e riprodurre le prove](#verifica)

<a id="architettura"></a>
## 1. Architettura e ordine di lettura

```mermaid
flowchart LR
    Web[Browser] -->|HTTP| API[FastAPI]
    API --> H[Harness]
    CLI[Terminale] --> H
    H <-->|Messaggi e proposte| A[OllamaModel]
    A <-->|HTTP| O[Ollama]
    H --> C[ClientSession MCP]
    C <-->|stdio| S[Server FastMCP]
    S --> B[Banking]
    B --> Q[database.sqlite]
    Q --> DB[(File SQLite)]
```

- **FastAPI** è il server HTTP della demo. Gestisce richieste e sessioni web e passa il lavoro all’harness. Il terminale usa lo stesso harness direttamente in Python.
- **Harness** è il codice di orchestrazione. Tiene la memoria del dialogo, decide quali strumenti mostrare al modello, controlla le sue proposte e separa la richiesta di bonifico dalla conferma.
- **Ollama** è il servizio che esegue il modello. L’adattatore `OllamaModel` gli manda messaggi e schemi dei tool. Una tool call prodotta dal modello è una proposta di nome e parametri.
- **MCP** è il protocollo con cui il client scopre gli strumenti e li invoca. **FastMCP**, importato da `mcp.server.fastmcp`, fornisce la classe del server nello SDK Python. Il catalogo bancario e le funzioni dei tool sono scritti in questo progetto.
- **`Banking`** applica le regole della demo. Per esempio, determina il conto della sessione e la commissione vigente. **`database.sqlite`** contiene le query eseguite tramite `sqlite3`. SQLite è un file locale gestito dalla libreria Python.

Nel percorso web l’API, l’harness e il client MCP vivono nello stesso processo Python. `open_session()` avvia un processo Python figlio per il server FastMCP. I due processi scambiano messaggi MCP su standard input e standard output (`stdio`). Il server chiama `Banking`, che usa `database.sqlite` per accedere al file. Ollama è un servizio separato raggiunto via HTTP all’indirizzo configurato. I punti d’ingresso e le dipendenze sono dichiarati in [pyproject.toml](../pyproject.toml).

### Tutti i file sotto `src`

| File | Responsabilità |
| --- | --- |
| [`bank_chat/__init__.py`](../src/bank_chat/__init__.py) | Identifica il package principale. |
| [`api/__init__.py`](../src/bank_chat/api/__init__.py) | Identifica il package HTTP e ne documenta lo scopo. |
| [`api/app.py`](../src/bank_chat/api/app.py) | Definisce modelli HTTP, rotte, sessioni e avvio di Uvicorn. |
| [`harness/__init__.py`](../src/bank_chat/harness/__init__.py) | Identifica il package dell’orchestrazione. |
| [`harness/session.py`](../src/bank_chat/harness/session.py) | Compone modello, client MCP, processo figlio, chiave di conferma e log per una sessione. |
| [`harness/ai_model.py`](../src/bank_chat/harness/ai_model.py) | Valida il TOML e traduce richieste e risposte Ollama nel contratto usato dall’harness. |
| [`harness/harness.py`](../src/bank_chat/harness/harness.py) | Gestisce domande, memoria breve, catalogo, proposte, conferme e ricevute. |
| [`backend/__init__.py`](../src/bank_chat/backend/__init__.py) | Identifica il package bancario. |
| [`backend/mcp_server.py`](../src/bank_chat/backend/mcp_server.py) | Espone i tool MCP e conserva il riepilogo in attesa. |
| [`backend/banking.py`](../src/bank_chat/backend/banking.py) | Definisce le strutture di dominio e le regole per letture, conversioni e bonifici. |
| [`backend/database/__init__.py`](../src/bank_chat/backend/database/__init__.py) | Identifica il package di persistenza. |
| [`backend/database/sqlite.py`](../src/bank_chat/backend/database/sqlite.py) | Apre le connessioni e contiene le query e le transazioni. |
| [`backend/database/schema.sql`](../src/bank_chat/backend/database/schema.sql) | Definisce le tabelle di conto, tariffe, cambi, bonifici e movimenti, con i loro vincoli. |
| [`backend/database/beneficiaries.sql`](../src/bank_chat/backend/database/beneficiaries.sql) | Definisce la rubrica, richiamata sia dal seed sia dall’aggiornamento. |
| [`backend/database/seed.py`](../src/bank_chat/backend/database/seed.py) | Genera i dati sintetici e aggiorna una demo già esistente. |

I file `__init__.py` sono vuoti o contengono una docstring. L’apertura delle connessioni e l’avvio del server avvengono nelle funzioni dedicate.

Per seguire una prima richiesta, partire da `api/app.py` nelle funzioni `start()` e `send()`, poi leggere `session.open_session()`, `Harness.run()` e `Harness.respond()`. Per seguire un bonifico, partire da `Harness.decide()` e passare per `execute_transfer()`, `Banking.execute()` e `sqlite.book_transfer()`. Il [diagramma delle classi](../docs/diagrams/classes.png) mostra le dipendenze principali.

### Concetti Python usati nella guida

| Costrutto | Come leggerlo nel progetto |
| --- | --- |
| `async def` e `await` | Una funzione può sospendersi mentre attende Ollama, MCP o un evento. Il chiamante attende il valore con `await`. |
| `with` e `async with` | Delimitano la durata di una risorsa. Per esempio, `with sqlite.connect(...)` chiude la connessione e gestisce le transazioni. `async with open_session(...)` gestisce modello, client e subprocess. |
| `@dataclass(frozen=True)` | Genera l’inizializzazione e impedisce di riassegnare gli attributi. `Turn`, `ModelReply` e `Transfer` usano questa forma. Una lista contenuta in una dataclass resta mutabile. |
| `BaseModel` e `Annotated` | Pydantic valida e serializza i dati. `Annotated` aggiunge vincoli ai tipi, per esempio il formato di un riferimento. FastAPI e FastMCP ricavano gli schemi dai tipi dichiarati. |
| `Protocol` | Descrive i metodi attesi. Basta fornire un oggetto con `complete()` compatibile per usare un modello simulato nei test. |
| `nonlocal` | Consente a una funzione interna di aggiornare una variabile della funzione che l’ha creata. I due tool di bonifico aggiornano così il `pending` del server MCP. |

<a id="sessione"></a>
## 2. Avvio della sessione e log

`session.py` contiene le scelte sintetiche `CL001` (Conto Base) e `CL002` (Conto Plus). `open_session(customer, db, log_dir, settings)` prepara un insieme di risorse per il profilo selezionato.

1. Genera una chiave casuale con `secrets.token_urlsafe(32)`. L’harness la usa per autorizzare la scrittura dopo la conferma esplicita. Il processo MCP la riceve nella variabile d’ambiente `BANK_CHAT_CONFIRMATION_KEY`.
2. Costruisce `StdioServerParameters` con `sys.executable`, l’interprete Python in uso, e gli argomenti `-m bank_chat.backend.mcp_server --db <percorso assoluto> --customer <profilo>`. Il profilo viene quindi fissato all’avvio del processo, prima di qualsiasi proposta del modello.
3. `session_log()` crea la cartella dei log se necessario, apre un nuovo TXT in UTF-8 con `mode="x"` e usa data, ora UTC e un suffisso casuale nel nome. Il formatter aggiunge data, livello e messaggio a ogni evento. Ogni sessione riceve una propria istanza di `Logger` e un proprio file.
4. Crea `OllamaModel`, apre i flussi con `stdio_client()`, costruisce `ClientSession(reader, writer)` e chiama `mcp.initialize()` con un limite di 10 secondi. La creazione del client Ollama prepara il collegamento HTTP. La prima generazione avviene alla prima chiamata a `complete()`.
5. `yield` consegna al chiamante la coppia `(Harness, percorso_log)`. Mentre il chiamante usa l’harness, client e processo MCP restano aperti.
6. All’uscita dal contesto asincrono vengono chiusi la sessione e il trasporto MCP. I `finally` chiudono il client Ollama, scrivono la fine della sessione e chiudono il gestore del log.

Il profilo usato nell’apertura di una chat viene letto da `Harness.profile()`. Il metodo chiama direttamente `get_profile`, controlla l’esito MCP e valida `structuredContent` come `Result`. Se manca un profilo valido solleva un errore. `profile_name()` restituisce il solo nome. Entrambi operano fuori dal ciclo di generazione del modello. [Sorgente della sessione](../src/bank_chat/harness/session.py) · [Sorgente dell’harness](../src/bank_chat/harness/harness.py)

<a id="modello"></a>
## 3. Configurazione e adattatore Ollama

`load_settings()` legge il TOML in modalità binaria con `tomllib`, estrae `[model]` e usa `ModelSettings` per la verifica. Il controllo in modalità strict, per esempio, evita di accettare una stringa al posto della temperatura numerica. `extra="forbid"` segnala chiavi inattese nella sezione. Il metodo verifica anche che `max_tokens` sia inferiore a `context`. Gli errori di validazione indicano i campi coinvolti. Gli errori di apertura o lettura riportano il percorso e la causa.

| Campo del TOML | Valore nel progetto | Come viene usato |
| --- | --- | --- |
| `name` | `qwen2.5:3b` | Identifica il modello passato a `client.chat()`. |
| `host` | `http://127.0.0.1:11434` | Indirizzo HTTP di Ollama, validato come `HttpUrl`. |
| `temperature` | `0.0` | Parametro di generazione compreso tra 0 e 2. |
| `context` | `4096` | Diventa `num_ctx`, compreso tra 2.048 e 131.072. |
| `max_tokens` | `384` | Diventa `num_predict`, positivo e al massimo pari a 8.192. |
| `timeout_seconds` | `90` | Limite configurato sul client HTTP, compreso tra 1 e 300 secondi. |
| `keep_alive` | `5m` | Permanenza richiesta a Ollama dopo l’uso. Accetta `0` o un intero positivo seguito da `s`, `m` o `h`. |

I valori vengono caricati all’avvio. Il cambio di `name` seleziona un altro modello disponibile nel servizio Ollama. Il percorso agentico richiede che il modello sappia produrre tool call. Il limite di 10 secondi per le chiamate MCP è separato dal timeout del client Ollama. [config.toml](../config.toml)

### Dal client HTTP a `ModelReply`

`Model` è il contratto con il metodo asincrono `complete(messages, tools)`. `OllamaModel.__init__()` crea un `AsyncClient`. `complete()` gli invia il modello, i messaggi, gli schemi dei tool e le opzioni del TOML con `stream=False`. Poi restituisce una `ModelReply` con questi campi:

- `text` contiene il testo restituito dal servizio, ripulito dagli eventuali blocchi delimitati da `<think>` secondo la logica del metodo.
- `calls` contiene le tool call convertite in dizionari con `model_dump()`.
- `input_tokens` e `output_tokens` riportano i conteggi forniti da Ollama, se presenti.
- `truncated` diventa vero quando Ollama restituisce `done_reason == "length"`.

Se il servizio risponde 404, `ModelError` suggerisce il comando per scaricare il modello configurato. Gli altri errori HTTP producono un messaggio con il codice restituito. Gli errori di connessione e timeout producono il messaggio che invita a verificare l’avvio di Ollama. `close()` rilascia il client HTTP. Il ciclo dell’harness usa `calls` e gli indicatori di esecuzione. Il testo libero in `ModelReply.text` viene conservato nella struttura dell’adattatore e il ciclo costruisce la risposta finale dai risultati dei tool o dai propri messaggi. [Sorgente dell’adattatore](../src/bank_chat/harness/ai_model.py)

<a id="harness"></a>
## 4. Harness e ciclo agentico

`Harness.__init__()` riceve modello, client MCP già inizializzato, chiave di conferma e logger. Li usa insieme a tre elementi di stato:

| Attributo | Uso |
| --- | --- |
| `history` | Gli ultimi quattro messaggi mantenuti dall’harness, fino a due coppie domanda-risposta. Servono per richieste collegate, ad esempio una conversione dopo una domanda sul cambio. |
| `pending_reference` | Riferimento dell’unico riepilogo in attesa di una decisione per questa sessione. I dati operativi della proposta risiedono nel processo MCP. |
| `last_submitted` | Ultimo riferimento di cui l’harness ha tentato la scrittura. Una conferma ripetuta per quel riferimento avvia una lettura della ricevuta. |

Il risultato pubblico `Turn` contiene sempre `text`. Un riepilogo da confermare ha `pending_reference` e `transfer` (`TransferDetails`), con `status="reply"`. Una ricevuta ha `receipt_reference`, `receipt` e `status="booked"`. Gli altri stati espliciti sono `cancelled`, `rejected` e `uncertain`. Anche un messaggio di errore ricevuto durante una lettura o una preparazione può avere `status="reply"`. `preview_turn()` converte la risposta di preparazione. `receipt_turn()` converte quella di scrittura o di recupero.

### 4.1 Da `run()` a `respond()`

1. `run(question)` registra la richiesta in forma filtrata e inizia a misurare la durata. Se è già pendente un bonifico, chiama `decide(..., confirmed=False)` prima di elaborare il nuovo messaggio.
2. `respond()` riconosce localmente alcuni riferimenti a conti altrui, codici `CL...` o `AC...`, richieste di investimento e messaggi oltre 1.500 caratteri. I primi due controlli usano espressioni regolari. L’isolamento dei dati del conto è applicato nel backend a prescindere dalla formulazione della domanda.
3. `requested_tools()` cerca un argomento nella domanda. Se trova insieme parole da bonifico e un riferimento all’euro o un IBAN riconoscibile, seleziona subito `preview_transfer`. Altrimenti controlla nell’ordine i temi ATM, bonifico, movimenti, saldo e informazioni bancarie. Poi prova a riconoscere cambio e conversione. Restituisce l’insieme associato al primo tema applicabile. Per una richiesta priva di tema riconosciuto restituisce un insieme vuoto.
4. `respond()` intercetta alcuni percorsi prima di Ollama. La consultazione della rubrica chiama direttamente `list_beneficiaries`. Per un bonifico riconosciuto cerca IBAN completi, scarta più IBAN distinti e convalida quello presente. Se trova solo l’inizio di un IBAN italiano, chiede il dato completo. Se manca un IBAN, prova `preview_saved_contact()`.
5. Per i turni che proseguono, `mcp.list_tools()` legge il catalogo con un limite di 10 secondi. L’harness traduce ciascun tool disponibile in `{"type": "function", "function": {...}}`, usando nome, descrizione e `inputSchema`. Filtra i tool in base al tema ed esclude sempre `get_profile`, `list_beneficiaries` ed `execute_transfer`. Quando la domanda chiede il proprio IBAN, il modello riceve `get_account_iban` come strumento pertinente e ne propone l’invocazione senza argomenti.
6. `cycle()` restituisce il turno. `respond()` ne conserva l’eventuale `pending_reference`. `run()` mantiene nella cronologia le ultime due coppie ammissibili. Esclude le richieste oltre il limite, i messaggi riconosciuti come bonifico o rubrica e i turni con un riepilogo da confermare. Quindi registra risposta e durata.

### 4.2 Bonifico a un contatto salvato

`preview_saved_contact()` cerca un solo importo, la valuta euro e una formulazione senza negazioni, valute estere o alternative riconosciute. Interroga `list_beneficiaries` quando questi controlli passano. `mentions_name()` compatta gli spazi, usa `casefold()` e cerca il nome intero con confini di parola. Per un solo contatto compatibile, il metodo passa a `preview_transfer` l’importo digitato e il nome e l’IBAN letti dalla rubrica. Più contatti compatibili fanno chiedere l’IBAN completo. Senza corrispondenze, il messaggio chiede il nome completo di un contatto oppure l’IBAN per un beneficiario esterno, secondo la formulazione iniziale. L’intero percorso di rubrica e preparazione avviene con codice Python e tool MCP.

### 4.3 Come gira `cycle()`

La prima chiamata al modello riceve il prompt `SYSTEM`, la memoria breve e la domanda corrente. Il prompt descrive il perimetro della banca demo, richiede di usare gli strumenti per i dati del conto e dà indicazioni sul formato degli importi e sul verso delle conversioni. Il catalogo viene passato separatamente dalla lista dei messaggi. Il ciclo ha **al massimo quattro consultazioni del modello e sei proposte di tool**. Il contatore include le proposte scartate. Ogni chiamata MCP è soggetta al timeout di 10 secondi.

| Esito durante un passaggio | Cosa fa il codice |
| --- | --- |
| Risposta troncata | Chiude il turno chiedendo di riformulare. |
| Nessuna tool call e tema bancario rilevato, senza errore precedente | Aggiunge un messaggio che chiede di usare lo strumento e prova un altro passaggio nei limiti del ciclo. |
| Nessuna tool call senza tema vincolante, oppure con un errore precedente | Ritorna la descrizione delle funzioni disponibili o il messaggio dell’ultimo errore. |
| Nome di tool assente dal catalogo del turno, argomenti non validi o risposta MCP non conforme | Registra il problema. Aggiunge al contesto un messaggio con ruolo `tool` e l’errore, così un passaggio successivo può correggerlo. |
| Proposta di `preview_transfer` con campi incoerenti | Interrompe il turno e chiede i dati del bonifico. |
| Proposta di `get_atm_fees` | Ricava `network` dalle parole della domanda. Se è riconoscibile una sola rete usa `own` o `other`. Altrimenti manda `None` per ottenere entrambe. |
| Risultato con `reference` o `receipt` | Restituisce subito il riepilogo o la ricevuta al chiamante. |
| Uno o più risultati testuali | Restituisce i messaggi dei tool, separati da una riga vuota. Una risposta applicativa `ok=False` può essere uno di questi messaggi, ad esempio un cambio non disponibile. |
| Limite raggiunto | Restituisce l’ultimo errore rilevante o invita a riformulare. |

Quando una lettura riesce, il testo prodotto dal backend va direttamente al cliente. Il modello può proporre più chiamate nello stesso passaggio. Il ciclo concatena gli esiti testuali di quel gruppo di chiamate e termina. I passaggi successivi servono soprattutto se occorre correggere una proposta o usare un tool che il modello aveva omesso.

`supported_preview()` è il controllo usato per una proposta di bonifico con IBAN esplicito. Cerca una richiesta di trasferimento senza negazioni riconosciute, un insieme di IBAN che coincida con quello proposto, una valuta euro senza valuta estera e il nome del beneficiario per intero. Cerca gli importi dopo avere rimosso l’IBAN dal testo e confronta i valori convertiti in `Decimal`. «50,00€» e `"50.00"` valgono entrambi 50 euro. «50 euro oppure 70 euro» contiene due valori e viene respinto. Il controllo usa la domanda corrente. I dati di un bonifico esterno vanno quindi forniti insieme. Le espressioni regolari coprono le formulazioni previste dalla demo e possono richiedere una riformulazione con frasi più complesse.

### 4.4 `call_tool()`, decisione e recupero

`call_tool()` passa nome e argomenti a `ClientSession.call_tool()` e legge `structuredContent`. Se MCP segnala `isError`, oppure se Pydantic rifiuta il risultato, restituisce `None`. Un `Result(ok=False, ...)` è una risposta MCP ricevuta e valida con un esito bancario negativo. Gli errori di trasporto, timeout e chiusura della connessione risalgono al chiamante. Durante una normale domanda `respond()` li traduce in un messaggio di indisponibilità.

`decide(reference, confirmed=...)` riceve una decisione esplicita per un riferimento. Se la conferma riguarda `last_submitted`, passa a `recover_receipt()`. Negli altri casi richiede una corrispondenza con `pending_reference` e lo azzera prima di procedere. Con `confirmed=False` ritorna `cancelled` senza chiamare il tool di scrittura. Con `confirmed=True` salva `last_submitted`, genera un codice HMAC-SHA256 sul riferimento con la chiave di sessione e chiama `execute_transfer`. Il modello resta fuori da questa fase. Un rifiuto bancario riconosciuto produce `rejected`.

Se il risultato della scrittura non è leggibile o il trasporto si interrompe, `recover_receipt()` chiama `list_movements` con `reference`. Una ricevuta trovata dà `booked`. Se la consultazione fallisce o manca una ricevuta leggibile, il turno è `uncertain` e include il riferimento. Questa procedura evita di mandare una seconda scrittura quando si ignora l’esito della prima. Il [sorgente di `Harness`](../src/bank_chat/harness/harness.py) contiene tutto il ciclo e le funzioni di supporto.

<a id="mcp"></a>
## 5. Server FastMCP e catalogo

`mcp_server.main()` legge `--db`, `--customer` e la chiave dalla variabile d’ambiente. Poi esegue `build_server(...).run(transport="stdio")`. `build_server()` crea `FastMCP("Banca Demo")`, un `Banking` legato al profilo e una variabile `pending` che appartiene a quel processo. `@server.tool()` registra le funzioni interne. Le annotazioni definiscono lo schema degli argomenti e il tipo di risultato. `Currency` accetta tre lettere, `Amount` è una stringa fino a 16 caratteri e `Reference` accetta 32 cifre esadecimali minuscole. Le regole bancarie più specifiche vengono applicate dopo questi vincoli d’ingresso.

| Tool MCP | Input principale | Azione e risultato |
| --- | --- | --- |
| `get_profile` | Nessuno | Legge nome, piano e identificativo di conto mascherato. Restituisce `Profile` e viene usato all’apertura della sessione. |
| `get_balance` | Nessuno | Legge il saldo disponibile del conto della sessione. |
| `get_account_iban` | Nessuno | Legge l’IBAN sintetico del conto della sessione e lo restituisce nel messaggio. L’harness maschera l’IBAN nei log ed esclude il turno dalla memoria inviata al modello. |
| `list_beneficiaries` | Nessuno | Legge la rubrica del profilo e fornisce testo e lista di `Beneficiary`. Una rubrica vuota è un esito valido. |
| `list_movements` | `limit` da 1 a 20, predefinito 5, e `reference` facoltativo | Legge i movimenti più recenti. Con un riferimento cerca una ricevuta esatta del conto della sessione. |
| `get_atm_fees` | `network` facoltativo, `own` o `other` | Legge le tariffe ATM vigenti di una rete o di entrambe. |
| `get_bank_info` | `assistenza` o `orari` | Legge dal catalogo testo, fonte e ultima data di aggiornamento. |
| `get_exchange_rate` | `base` e `quote`, per impostazione iniziale `EUR` e `USD` | Mostra l’ultimo tasso disponibile per la coppia. |
| `convert_currency` | `amount`, `base`, `quote` | Calcola la conversione usando il tasso conservato. |
| `preview_transfer` | `iban` fino a 64 caratteri prima della normalizzazione, `beneficiary` fino a 80, `amount` | Legge conto, commissione e saldo. Sostituisce la proposta in memoria e restituisce riepilogo, scadenza e riferimento casuale. |
| `execute_transfer` | `reference` e `authorization` | Valida la conferma e chiama la transazione bancaria con i dati già conservati. Restituisce una ricevuta o un esito di rifiuto. |

Il tipo `Result` è la struttura comune del server. Contiene `ok` e `message`. I campi opzionali `reference`, `profile`, `transfer`, `beneficiaries` e `receipt` trasportano i dati strutturati. `reply()` esegue un’operazione bancaria, converte un `BankError` in un messaggio applicativo e traduce `sqlite3.Error` in un messaggio generico. Per una `TransferReceipt` fornisce sia il testo sia l’oggetto. `get_profile`, `list_beneficiaries` e `preview_transfer` costruiscono direttamente il loro `Result`. Per un errore SQLite in rubrica, il tool suggerisce il comando `bank-chat-seed --upgrade`.

`preview_transfer()` cancella il precedente `pending` prima di tentarne uno nuovo, anche se il nuovo tentativo viene rifiutato. Il riferimento proviene da `secrets.token_hex(16)`. `execute_transfer()` ricalcola l’HMAC a partire dalla chiave e dal riferimento e confronta il risultato con `secrets.compare_digest()`. Richiede una chiave configurata. Solo con autorizzazione valida può consumare il `pending` se il riferimento coincide. Poi chiama `Banking.execute()` anche quando la proposta manca, così può ritrovare una ricevuta già contabilizzata per quel riferimento. Il profilo proviene dall’avvio del processo. Nessun tool accetta un `customer_id` o un `account_id` da scegliere durante la chat. [Sorgente FastMCP](../src/bank_chat/backend/mcp_server.py) · [Schemi effettivi dei tool](../docs/TOOL_MCP.md)

<a id="banking"></a>
## 6. Classi e regole bancarie

| Tipo in `banking.py` | Cosa rappresenta |
| --- | --- |
| `Profile` | Nome del cliente, conto mascherato e nome del piano. |
| `Beneficiary` | Nome e IBAN di un contatto della rubrica. |
| `TransferDetails` | Dati mostrati per la conferma, con conto mascherato, IBAN completo, beneficiario, importo, commissione, totale e scadenza. |
| `Transfer` | Dataclass immutabile in memoria nel processo MCP. Contiene l’identificativo interno del conto, il riferimento e i dati da contabilizzare. `details()` costruisce `TransferDetails`. `summary()` produce il corrispondente testo leggibile. |
| `TransferReceipt` | Dati di un bonifico registrato, riferimento, IBAN mascherato e saldo osservato al momento della lettura. `text()` produce la versione leggibile con importi in euro. |
| `BankError` | Eccezione applicativa destinata a essere tradotta in un messaggio, per esempio fondi insufficienti. |
| `Banking` | Servizio con percorso del database e `customer_id` fissati per il processo. Ogni operazione usa una connessione aperta per il tempo necessario. |

### 6.1 Formati e letture

- `decimal_amount()` accetta importi positivi fino a `999999999.99`, con fino a nove cifre intere e due cifre decimali. Riconosce sia virgola sia punto decimale. Il formato esclude segni, notazione scientifica e separatori delle migliaia. L’importo viene trasformato in `Decimal` prima di ricavarne i centesimi.
- `normalize_iban()` elimina gli spazi e porta le lettere in maiuscolo. `valid_iban()` controlla il formato italiano da 27 caratteri, sposta i primi quattro caratteri in coda, converte le lettere in valori da 10 a 35 e verifica che il resto della divisione per 97 sia 1. È un controllo formale. Il progetto usa conti sintetici.
- `money()` divide i centesimi per 100 con aritmetica decimale e mostra due cifre decimali con la virgola e il codice valuta. `119900` diventa `1199,00 EUR`.
- `account()` chiama `sqlite.own_account()` con `self.customer_id`. `profile()` e `balance()` usano questa riga con i dati del conto, del cliente e del piano. `beneficiaries()` usa direttamente `self.customer_id` per la rubrica. Queste letture sono vincolate anche se la domanda al modello cambia.
- `movements()` legge il conto della sessione. Se c’è un riferimento, cerca una ricevuta per quel conto e quel riferimento. Altrimenti costruisce un elenco con data, descrizione e importo firmato dei movimenti più recenti.
- `atm_fees()` cerca le tariffe del piano valide nel giorno corrente UTC. `active_fees()` le ordina per rete e data di inizio decrescente. `setdefault()` conserva la prima tariffa per rete. Se la rete manca, il metodo mostra entrambe le voci, indicando anche quando una tariffa è assente.
- `info()` legge una voce del catalogo comune `bank_info`. `exchange()` normalizza le valute, legge il riferimento sintetico più recente e mostra data, fonte e uso informativo. Nel verso diretto moltiplica per il tasso salvato. Nel verso inverso divide per il tasso salvato. Arrotonda l’importo convertito al centesimo con `ROUND_HALF_UP`. Il tasso mostrato ha al massimo sei decimali, mentre il calcolo usa il valore salvato. Con `1 EUR = 1,10 USD`, `100 USD / 1,10` dà `90,91 EUR` dopo arrotondamento.
- `transfer_fee()` cerca la commissione vigente del piano per l’operazione `transfer` e la rete `online`. Se manca, segnala un errore di dominio.

### 6.2 Preparazione e scrittura del bonifico

`Banking.preview()` valida IBAN, nome e importo. Per il beneficiario controlla che il nome, normalizzato negli spazi, abbia da 2 a 80 caratteri e contenga almeno una lettera. Il nome di un beneficiario esterno è quello dichiarato nella domanda. Il backend applica il controllo formale dell’IBAN e la demo contabilizza solo l’addebito sul conto di partenza. `preview()` cerca il conto del profilo, determina la commissione e confronta il saldo con **importo più commissione**. In caso positivo restituisce un `Transfer` con scadenza a tre minuti dall’istante UTC della preparazione. Usa una connessione in sola lettura.

`Banking.execute()` usa una connessione in scrittura e segue questo ordine:

1. Apre `BEGIN IMMEDIATE`, ricava il conto della sessione e cerca una ricevuta per quel riferimento. Se il bonifico risulta già registrato, restituisce la ricevuta esistente senza ripetere l’addebito.
2. Controlla che la proposta esista, abbia riferimento e conto corretti e sia ancora valida. Ricontrolla la commissione. Se è cambiata, richiede una nuova proposta e una nuova conferma.
3. `sqlite.book_transfer()` tenta l’aggiornamento del saldo con una condizione sul saldo corrente, poi inserisce il bonifico e il movimento. Se l’aggiornamento interessa zero righe, segnala saldo insufficiente.
4. Rilegge la ricevuta nella stessa transazione. Se manca il movimento corrispondente solleva `BankError`, causando il rollback. In caso positivo `receipt_from_row()` costruisce la ricevuta e `connect()` conclude la transazione prima che il risultato venga consegnato al chiamante.

La prima ricevuta contiene il saldo disponibile subito dopo l’addebito. Una nuova consultazione della ricevuta legge il saldo disponibile in quel momento, che può essere diverso se ci sono stati altri movimenti. Il saldo storico della singola operazione non è una colonna di `transfers`. Il campo `balance_cents` della ricevuta viene dalla riga di `accounts` nello stesso `SELECT`. [Sorgente di `Banking`](../src/bank_chat/backend/banking.py)

<a id="database"></a>
## 7. Schema SQLite e query

Il file predefinito è `data/runtime/bank.sqlite3`. I profili cliente e i conti sono entità distinte. Per esempio, `CL001` è il cliente e `AC001` è il suo conto. Gli importi contabilizzati sono interi in centesimi. I tassi sono salvati come testo e letti in `Decimal`. Date e timestamp sono testo in formato ISO. Le tariffe e i cambi vengono cercati con la data corrente UTC.

| Tabella | Campi, relazioni e vincoli da seguire |
| --- | --- |
| `customers` | `id` come chiave primaria e `name`. Il saldo è in `accounts`. |
| `fee_plans` | `id` e `name`. Un piano può essere condiviso da più conti. |
| `accounts` | `id`, `customer_id` univoco, `plan_id`, `currency`, `balance_cents` e `iban` univoco quando presente. Le chiavi esterne collegano cliente e piano. `UNIQUE(customer_id)` permette al massimo un conto per cliente. La valuta ammessa è EUR e il saldo deve essere almeno zero. |
| `fees` | Piano, operazione, rete, inizio e fine validità e costo. La chiave è `(plan_id, operation, network, valid_from)`. Una fine `NULL` indica assenza di limite. L’intervallo è inclusivo e il costo è almeno zero. |
| `bank_info` | Catalogo comune, con `topic` come chiave e campi `answer`, `updated_on`, `source`. |
| `exchange_rates` | Coppia `base`/`quote`, `rate`, `effective_on`, `source`. La chiave include la data. Le due valute devono essere diverse. |
| `transfers` | Riferimento univoco, conto debitore, beneficiario, IBAN, importo positivo, commissione e timestamp. Una riga rappresenta un bonifico già registrato. |
| `movements` | ID intero, conto, eventuale riferimento al bonifico, timestamp, descrizione e importo diverso da zero. Il riferimento è univoco quando presente. Più movimenti ordinari possono avere `NULL`. L’indice su `(account_id, booked_at, id)` supporta la ricerca cronologica per conto. |
| `beneficiaries` | `customer_id`, `name`, `iban`. La chiave `(customer_id, iban)` impedisce di inserire lo stesso IBAN due volte per lo stesso cliente. Lo schema controlla la lunghezza, mentre `valid_iban()` verifica forma e checksum al momento della preparazione. Più clienti possono salvare lo stesso IBAN. |

`schema.sql` definisce le prime otto tabelle. `beneficiaries.sql` usa `CREATE TABLE IF NOT EXISTS` ed è caricato sia dal seed sia dall’aggiornamento. Il nome e l’IBAN vengono copiati dal riepilogo in `transfers`. La ricevuta rimane consultabile indipendentemente dal contenuto successivo della rubrica. [Schema principale](../src/bank_chat/backend/database/schema.sql) · [Schema rubrica](../src/bank_chat/backend/database/beneficiaries.sql) · [Diagramma ER](../docs/diagrams/database.png)

### 7.1 Connessioni, transazioni e concorrenza

`connect(path, write=False)` apre il file via URI SQLite con `mode=ro` per letture e `mode=rw` per scritture. Entrambe le modalità richiedono che il file esista. Il timeout di connessione configurato per SQLite è di tre secondi in caso di contesa su un lock. `row_factory = sqlite3.Row` permette accessi come `row["balance_cents"]`. Ogni connessione abilita `PRAGMA foreign_keys = ON`. Il contesto `with connection:` esegue commit al termine o rollback se il blocco solleva un’eccezione. `closing()` chiude anche la connessione.

Con `write=True`, `BEGIN IMMEDIATE` riserva la scrittura prima di leggere conto e ricevuta. In presenza di due conferme contemporanee, le transazioni di scrittura sul file sono serializzate. La seconda transazione può ritrovare il riferimento già registrato oppure, se riguarda un bonifico diverso, rivalutare il saldo aggiornato. La condizione `balance_cents >= totale` nell’`UPDATE` protegge il saldo al momento della scrittura. Fallire in una fase successiva fa annullare l’intera transazione.

### 7.2 Mappa delle funzioni SQL

| Funzione | Cosa leggere nella query |
| --- | --- |
| `own_account()` | Join fra `accounts`, `fee_plans` e `customers`, filtrato per cliente. |
| `beneficiaries()` | Filtro per cliente e ordinamento per nome senza distinzione di maiuscole secondo la collation SQLite `NOCASE`, poi IBAN. |
| `active_fees()` | Piano e operazione, intervallo valido, ordinamento dal `valid_from` più recente per rete. |
| `recent_movements()` | Filtro per conto, ordinamento decrescente per timestamp e ID, `LIMIT` parametrizzato. |
| `bank_info()` | Cerca una sola voce per argomento. |
| `latest_rate()` | Considera entrambi i versi della coppia. Sceglie quello con data più recente fino a oggi, preferendo il verso richiesto a parità di data. |
| `receipt()` | Legge bonifico e saldo con un join. Richiede anche l’esistenza del movimento sullo stesso conto e filtra per conto e riferimento. |
| `book_transfer()` | Aggiorna il saldo se sufficiente, inserisce `transfers`, poi `movements` con `-totale` e causale `Bonifico a <beneficiario>`. Commit e rollback spettano alla transazione aperta dal chiamante. |

Le condizioni usano parametri SQLite `?`. I tool offrono un catalogo di operazioni con argomenti tipizzati e le query sono definite nel modulo Python. [Sorgente delle query](../src/bank_chat/backend/database/sqlite.py)

<a id="seed"></a>
## 8. Generazione e aggiornamento del database

`bank-chat-seed` richiama `seed.main()`. Il comando accetta `--db` e, per le basi già create, `--upgrade`. Il percorso predefinito è quello condiviso con la demo. Un errore di file o database causa uscita con codice 1.

1. `seed_database()` sceglie la data ricevuta o `date.today()`, crea la cartella genitore e rifiuta un percorso già esistente. Prepara `Faker("it_IT")` con seed 26 per produrre nomi ripetibili.
2. Apre un file temporaneo sotto la cartella di destinazione e applica `schema.sql`. `populate()` aggiunge clienti, rubriche, piani, conti, tariffe, catalogo, tassi e movimenti in una transazione.
3. Pubblica il file completo con `hardlink_to()`. Se un altro popolamento ha già creato il file di destinazione, il collegamento fallisce. La cartella temporanea viene rimossa all’uscita.

| Dato di test | Conto Base | Conto Plus |
| --- | --- | --- |
| Cliente e conto | `CL001` → `AC001` | `CL002` → `AC002` |
| Saldo disponibile | 1.250,00 EUR | 22,00 EUR |
| Movimenti iniziali | Rimborso di 1.300,00 EUR e pagamento carta di 50,00 EUR | Rimborso di 30,00 EUR e pagamento carta di 8,00 EUR |
| ATM della banca / altri ATM | 0,00 / 1,50 EUR | 0,00 / 0,50 EUR |
| Commissione bonifico online | 1,00 EUR | 0,00 EUR |
| Rubrica | Francesco Rossi, Giulia Bianchi, Studio Verdi | Elena Moretti, Luca Ferri, Marina Riva |

`prepare_beneficiaries()` crea la tabella della rubrica, produce IBAN dimostrativi con ABI e CAB pari a zero e calcola le cifre di controllo. Inserisce i contatti solo per i clienti demo già presenti e ignora un conflitto sulla chiave `(customer_id, iban)`. `populate()` inserisce anche EUR/USD a `1.08` con data di trenta giorni prima e a `1.10` con data del seed. I dati e le descrizioni rappresentano una banca fittizia.

`upgrade_database()` riutilizza `prepare_beneficiaries()` e aggiorna le vecchie causali generiche dei movimenti demo. Per i bonifici già contabilizzati usa il beneficiario presente in `transfers`. Opera in scrittura su un file esistente e conserva righe dei movimenti, importi e saldi. [Sorgente del seed](../src/bank_chat/backend/database/seed.py)

<a id="api"></a>
## 9. API HTTP e sessioni web

`bank-chat-web` richiama `api.app.main()`. La funzione legge `--host`, `--port`, `--db`, `--config` e `--logs`, controlla il file SQLite e avvia Uvicorn su `127.0.0.1:8000` per impostazione iniziale. `create_app()` registra le rotte. Se il build `frontend/web/dist/` esiste lo serve all’indirizzo della stessa applicazione. Senza build, `frontend_missing()` risponde a `/` con `503` e indica come compilarlo. Le rotte `/api/...` restano disponibili.

### 9.1 Modelli delle richieste e stato della sessione

| Tipo | Dati e vincoli |
| --- | --- |
| `OpenChat` | `profile` è il codice selezionato. La rotta verifica che sia in `DEMO_PROFILES`. |
| `Message` | `text` da 1 a 1.500 caratteri dopo avere rimosso gli spazi all’inizio e alla fine. |
| `Decision` | `reference` nel formato definito da `Reference` e `confirmed` booleano JSON strict. `true` è valido, `"true"` viene respinto. |
| `ChatInfo` | `Profile`, momento di apertura UTC e `context` casuale che identifica la chat aperta. |
| `ChatState` | `chat`, eventuale `pending` e ultimo `decision`, restituiti alla ripresa della sessione. |
| `WebSession` | `Future` `ready` con coppia `(Harness, ChatInfo)`, eventi `stop` e `closed`, `lock`, ultimo accesso (`touched`), riepilogo ed esito da restituire al browser. |

I modelli di ingresso rifiutano campi extra. `WebSession.serve()` apre il contesto di `open_session()`, legge il profilo via MCP e risolve `ready` con i dati dell’apertura. Poi attende l’evento `stop`. Lo stesso task apre e chiude il trasporto, come richiesto dai contesti asincroni di AnyIO. Un errore di apertura fa fallire `ready` con `503`. Il blocco `finally` segnala sempre `closed`.

`create_app()` mantiene un dizionario `sessions` in memoria. Il `lifespan` carica il TOML all’avvio e crea un `TaskGroup` per le sessioni e un task di pulizia. `clean_idle()` controlla ogni 60 secondi le sessioni inattive da almeno 30 minuti, saltando quelle con un’operazione in corso. `close_session()` rimuove la voce dal dizionario, acquisisce il lock, segnala `stop` e aspetta la chiusura. Allo spegnimento `lifespan` interrompe la pulizia e chiude le sessioni rimaste.

### 9.2 Come viene identificata una richiesta

1. La selezione iniziale simula l’identità del cliente per la demo. `start()` chiude la precedente sessione indicata dal cookie, controlla il limite di otto sessioni e apre un processo MCP per il profilo scelto. Quando `ready` è risolto, risponde con `ChatInfo` e un cookie `bank_chat_demo`. Il cookie contiene un token casuale con `HttpOnly`, `SameSite=Strict` e `Secure` se la richiesta è HTTPS.
2. `current_session()` legge il cookie, trova la sessione, acquisisce il lock, verifica che sia ancora presente, pronta e attiva e aggiorna `touched`. Il lock resta acquisito per il lavoro che usa quella dipendenza, così due turni o decisioni della stessa sessione vengono elaborati in sequenza.
3. `same_chat()` controlla anche `X-Chat-Context`. Dopo un cambio di profilo, una pagina con il vecchio header può trovarsi a inviare il nuovo cookie del browser. Il confronto le risponde `409`, chiedendo di ricaricare. `GET /api/session` usa il solo cookie per consentire la ripresa del contesto corretto.
4. Il middleware `api_headers()` rifiuta le richieste `/api/` con `Sec-Fetch-Site: cross-site` e aggiunge `Cache-Control: no-store` alle risposte che attraversano la rotta.

### 9.3 Rotte e funzioni

| Rotta | Funzione | Cosa fa |
| --- | --- | --- |
| `GET /api/profiles` | `profiles()` | Restituisce le opzioni demo. |
| `POST /api/session` | `start()` | Valida il profilo, apre la sessione e restituisce `201`. Profilo sconosciuto dà `400`. Troppe sessioni o errore di apertura danno `503`. |
| `GET /api/session` | `info()` | Restituisce profilo, riepilogo in sospeso e ultimo esito in memoria. |
| `DELETE /api/session` | `end()` | Con il lock già acquisito rimuove la sessione, attende la chiusura, elimina il cookie e restituisce `204`. |
| `POST /api/messages` | `send()` | Consegna il testo a `Harness.run()`, aggiorna `pending` con l’eventuale riepilogo e restituisce un `Turn`. |
| `POST /api/transfer/decision` | `decide()` | Chiama `Harness.decide()`. Se il riferimento coincide con `pending`, lo rimuove e memorizza l’esito come `decision`. |
| `GET /api/receipts/{reference}` | `receipt()` | Chiama `Harness.recover_receipt()`. Se trova la ricevuta attesa dall’ultimo esito salvato, aggiorna `decision`. |

Un cookie assente, una sessione scaduta o un token sconosciuto producono `401`. FastAPI restituisce `422` per i corpi delle richieste che non rispettano gli schemi. Gli esiti bancari come `cancelled`, `rejected` e `uncertain` viaggiano nel `Turn`, distinto dal codice di stato HTTP. [Sorgente FastAPI](../src/bank_chat/api/app.py) · [Sequenza web](../docs/diagrams/web_sequence.png)

### Dove si trova ogni dato mentre il programma gira

| Posizione | Stato conservato |
| --- | --- |
| API, `WebSession` | Profilo e contesto HTTP, riferimento al task, dati del riepilogo e ultimo esito utili quando si ricarica la pagina. |
| Harness | Fino a due coppie di messaggi, riferimento attualmente confermabile e ultimo riferimento inviato in scrittura. |
| MCP, `pending` | `Transfer` completo da usare alla conferma. Un annullamento lato harness toglie il riferimento confermabile. Il riepilogo MCP rimane in memoria fino a sostituzione, consumo o chiusura del processo, ed è soggetto al controllo di scadenza. |
| SQLite | Dati del conto, condizioni, rubrica, bonifici contabilizzati e movimenti. I bonifici registrati sopravvivono alla chiusura della chat. |

Il ricaricamento può riprendere la sessione in memoria finché il processo API resta attivo. Il riavvio del processo azzera le sessioni e lascia disponibili i dati già confermati nel file SQLite. `ChatState` fornisce solo profilo, proposta e ultima decisione.

<a id="flussi"></a>
## 10. Tre flussi seguiti dall’inizio alla fine

### A. Saldo e commissioni

Con il Conto Base appena creato, «Quanto ho sul conto?» segue questo percorso:

1. L’API passa il testo a `Harness.run()` dopo i controlli di sessione.
2. `requested_tools()` riconosce il saldo. `list_tools()` ricava lo schema e l’harness mostra solo `get_balance` al modello.
3. Se il modello propone `get_balance({})`, `call_tool()` lo inoltra via MCP. FastMCP chiama `Banking.balance()`, che apre SQLite in sola lettura e prende il saldo di `AC001` tramite il cliente `CL001`.
4. Il server restituisce un `Result` con `message`. `cycle()` ne ricava il `Turn` con saldo `1250,00 EUR` e lo restituisce all’API. La coppia domanda-risposta può entrare nella memoria breve.

Con «Quanto costa un prelievo ATM di un’altra banca?» il percorso usa `get_atm_fees`. L’harness imposta `network="other"` in base alla domanda anche se il modello aveva proposto `own`. `Banking.atm_fees()` usa il piano del conto. Con il dataset iniziale la risposta è 1,50 EUR per il Base e 0,50 EUR per il Plus.

### B. Cambio e conversione in due turni

«Qual è il cambio euro dollaro?» apre la consultazione del tasso. Con la proposta `get_exchange_rate(base="EUR", quote="USD")`, il tool legge il riferimento sintetico più recente e restituisce `1 EUR = 1,1 USD`, la data e la fonte. Con «E 100 dollari quanti euro sono?» l’harness include domanda e risposta precedenti nei messaggi e restringe il catalogo a `convert_currency`. La proposta attesa usa `amount="100"`, `base="USD"`, `quote="EUR"`. Il database trova la coppia nel verso opposto e il codice calcola `100 / 1,10`, ottenendo `90,91 EUR` al centesimo. Questi passaggi sono riprodotti con un modello simulato in [test_harness.py](../tests/test_harness.py).

### C. Bonifico da 50 euro a Studio Verdi

| Passo | Funzioni coinvolte | Risultato atteso su un Conto Base appena popolato |
| --- | --- | --- |
| Richiesta «Fai un bonifico di 50 euro a Studio Verdi» | `Harness.respond()` → `preview_saved_contact()` → `list_beneficiaries` | Un solo contatto coincide con il nome della domanda. L’harness usa l’IBAN sintetico della rubrica e l’importo digitato. |
| Riepilogo | `preview_transfer` → `Banking.preview()` → `sqlite.own_account()` e `sqlite.active_fees()` | Importo 50,00 EUR, commissione 1,00 EUR, totale 51,00 EUR, validità di tre minuti. Il saldo resta 1.250,00 EUR fino alla conferma. |
| Conferma esplicita | `Harness.decide()` → `execute_transfer` | L’harness autorizza il riferimento esatto. Il server verifica l’HMAC e usa i dati conservati. |
| Contabilizzazione | `Banking.execute()` → `sqlite.book_transfer()` → `sqlite.receipt()` | `accounts.balance_cents` passa da `125000` a `119900`. Vengono salvati un bonifico con `amount_cents=5000`, `fee_cents=100` e un movimento di `-5100` con causale `Bonifico a Studio Verdi`. |
| Risposta e verifica | `TransferReceipt` → `Result` → `Turn` | La ricevuta mostra il riferimento, l’IBAN mascherato e il nuovo saldo di 1.199,00 EUR. La conferma ripetuta cerca la ricevuta e mantiene un solo addebito. |

Per leggere i contratti durante il debug, seguire come cambia il contenitore del riferimento. Nel risultato MCP della preparazione è `Result.reference`. L’harness lo copia in `Turn.pending_reference`. La richiesta di conferma lo rimanda come `Decision.reference` e il server lo usa come chiave di `transfers`. A operazione riuscita lo si ritrova in `Turn.receipt_reference` e in `Turn.receipt.reference`. La ricevuta contiene i campi in centesimi, mentre `Turn.text` riporta gli stessi importi formattati in euro.

Per un beneficiario esterno si scrivono importo in euro, nome e IBAN completo nella stessa domanda. Prima della fase di riepilogo il modello propone `preview_transfer` e l’harness passa per `supported_preview()`. Da `Banking.preview()` in poi il flusso è lo stesso. Con un IBAN incompleto o un importo ambiguo, il turno si ferma alla richiesta di chiarimento. Se sul Conto Plus si provano a inviare 50 euro con dati corretti, i 22 euro iniziali sono insufficienti già in preparazione.

Se il cliente annulla, lo stato è `cancelled` e SQLite rimane invariato. Se la proposta è scaduta o è cambiata la commissione, la conferma restituisce un rifiuto e serve un nuovo riepilogo. Se la scrittura è avvenuta ma la risposta MCP si perde, una lettura della ricevuta può recuperare il bonifico già registrato. [Diagramma della sequenza di bonifico](../docs/diagrams/sequence.png) · [Scenari verificati nella demo web](../docs/SCENARI_WEB.md)

<a id="verifica"></a>
## 11. Leggere i log e riprodurre le prove

Un TXT corrisponde a una sessione e i timestamp sono in UTC. Per seguire una domanda nel log aprire `Richiesta cliente`, poi cercare le righe successive fino a `Risposta` e `Durata richiesta`.

| Riga da cercare | Come leggerla |
| --- | --- |
| `Modello` e `Messaggi al modello` | Numero del passaggio, nomi dei tool disponibili e copia filtrata della lista di messaggi che il client sta per inviare. Gli schemi dei tool passano separatamente da quella lista. |
| `Token` | Conteggi di input e output del passaggio, quando forniti dal modello. Un percorso locale può produrre righe `Tool` senza produrne di `Modello`. |
| `Tool` ed `Esito tool` | Nome, parametri filtrati e risposta. Un `WARNING` su `Esito tool` può indicare un rifiuto bancario valido, come fondi insufficienti. |
| `Proposta rifiutata` ed `Errore tool` | Controllo dell’harness, errore MCP o risposta strutturata non valida. |
| `Conferma cliente` | Riferimento e decisione sul riepilogo. Appartengono a una fase successiva alla domanda che ha creato il riepilogo. |
| `Trasporto MCP` e `Ricevuta` | Indisponibilità del canale o tentativo di recupero dopo un esito incerto. |

`private_question()` sostituisce le domande riconosciute come bonifico con un messaggio generico, anche se l’IBAN è incompleto. `redact()` lavora anche su liste e dizionari. Oscura gli IBAN riconosciuti e campi come `beneficiary`, `iban` e `authorization`, omette l’elenco di rubrica e maschera nomi nelle causali testuali riconosciute. `logged()` restituisce testo o JSON leggibile. `call_tool()` esclude il campo `authorization` prima di formattare il log. Il filtro riguarda la copia di tracciamento. I parametri effettivi continuano a raggiungere il tool e i messaggi effettivi raggiungono il modello quando il turno lo usa. Il filtro copre campi e forme note della demo.

### Test da affiancare ai sorgenti

Con le dipendenze di sviluppo installate, dalla radice si può eseguire `python -m pytest -q`. La suite contiene verifiche di dominio, prove con un subprocess MCP reale e prove HTTP con un modello simulato. Usa database temporanei. I marker `use_case` collegano gli scenari al diagramma dei casi d’uso.

| File di test | Percorso da seguire durante la revisione |
| --- | --- |
| [`test_banking.py`](../tests/test_banking.py) | Seed che conserva una base esistente, concorrenza con lo stesso riferimento o con riferimenti diversi, scadenza, tariffa cambiata, rollback se fallisce il movimento e aggiornamento della rubrica. |
| [`test_mcp.py`](../tests/test_mcp.py) | Isolamento di profilo, saldo e movimenti, consultazione delle condizioni, chiave e profilo usati per autorizzare la scrittura. |
| [`test_harness.py`](../tests/test_harness.py) | Validazione delle proposte, tool inventato e recupero del ciclo, memoria breve, cambio, rubrica, conferma senza modello, perdita della risposta di scrittura e mascheramento dei log. |
| [`test_web.py`](../tests/test_web.py) | Cambio profilo e contesto, riepilogo ripristinato, annullamento, doppia conferma, saldo in ricevuta e isolamento del recupero. |

Per rileggere il flusso in autonomia, annotare per ciascuna chiamata il dato in ingresso, il processo che lo riceve e l’eventuale effetto persistente. Nel bonifico, confrontare importo, commissione, `pending_reference` e `receipt_reference` tra i passaggi. Nel cambio, verificare chi sceglie la coppia, chi legge il tasso e chi arrotonda il risultato. Per completare la revisione, seguire il caso in cui due conferme partono da sessioni diverse e il caso in cui una ricevuta viene cercata dopo la perdita della risposta. [Mappa dei casi d’uso e delle prove](../docs/DIAGRAMMI.md)
