# AI Harness Bank Chat

Prototipo di un assistente AI, con relativo harness e MCP, per l’home banking sviluppato per una tesi di laurea in Informatica. Dopo aver scelto un profilo demo, si può conversare in linguaggio naturale con l’assistente dal terminale o dal browser. La chat permette di consultare il conto, convertire importi tra valute e gestire un portafoglio azionario simulato. La demo usa dati sintetici e richiede una conferma esplicita per registrare ogni bonifico, acquisto o vendita. La ricevuta riporta il saldo aggiornato.

Le due interfacce condividono un harness che interpreta le richieste con un modello locale eseguito da Ollama e invoca gli strumenti bancari esposti da FastMCP tramite il protocollo MCP. Il backend conserva i dati in SQLite. Nella versione web, FastAPI serve l’interfaccia React.

## Prerequisiti

- Python 3.12 o successivo e [Ollama](https://ollama.com/download).
- Per la chat web, Node.js con npm. È consigliato Node.js 24 LTS. Sono supportati anche Node.js 22 dalla versione 22.13 e le versioni da 24 in poi.
- Una connessione Internet al primo avvio, per scaricare le dipendenze e il modello.

Aprire Ollama oppure avviarlo con `ollama serve` e lasciare il servizio in esecuzione. Eseguire i comandi di avvio dalla radice del progetto.

## Avvio rapido con Fire Up

Per usare la chat da terminale, eseguire il comando seguente.

```sh
python3 fire-up.py --cli
```

Per usare la chat nel browser, avviare il server web e aprire [http://127.0.0.1:8000](http://127.0.0.1:8000).

```sh
python3 fire-up.py --web-ui
```

Su Windows, usare `py -3.12` al posto di `python3`.

Lo script crea `.venv` quando manca, installa le dipendenze del progetto, scarica il modello configurato se assente e prepara il database sintetico al primo avvio. In modalità web compila anche l’interfaccia React. Senza opzioni lo script avvia la chat web. Con `-h` mostra le opzioni disponibili.

Su ogni PC, partire da una copia locale scrivibile del repository e generare `.venv` e `frontend/web/node_modules` sul posto. Usare un volume con supporto ai collegamenti fisici, come APFS, NTFS o ext4, per consentire la creazione del database. Se Python su Linux distribuisce `venv` a parte, installare anche il pacchetto della distribuzione corrispondente alla versione di Python in uso.

## Avvio manuale

Su macOS e Linux, creare e attivare l’ambiente virtuale.

```sh
python3 -m venv .venv
source .venv/bin/activate
```

Su Windows, usare PowerShell con Python 3.12 installato.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Installare le dipendenze Python, scaricare il modello predefinito e creare il database sintetico.

```sh
python -m pip install -r requirements.txt
ollama pull qwen2.5:3b
bank-chat-seed
```

Eseguire `bank-chat-seed` solo al primo avvio. Il database si trova in `data/runtime/bank.sqlite3`.

### CLI

Con `.venv` attivo e Ollama in esecuzione, avviare la CLI.

```sh
bank-chat
```

### Chat web

Con `.venv` attivo e Ollama in esecuzione, installare le dipendenze web, compilare React e avviare il server.

```sh
python -m pip install -e ".[web]"
npm --prefix frontend/web ci --include=dev
npm --prefix frontend/web run build
bank-chat-web
```

Aprire [http://127.0.0.1:8000](http://127.0.0.1:8000). Ai lanci successivi basta `bank-chat-web` con Ollama in esecuzione e il venv attivo. Ripetere la compilazione se cambia la UI.

## Provare la demo

All’avvio selezionare **Conto Base**. Nella versione web, la schermata di scelta mostra il saldo iniziale, la commissione per i bonifici e quella per i prelievi presso altre banche. Per consultare le funzioni disponibili, usare il pulsante **Aiuto** nel browser o il comando `/aiuto` nel terminale.

### Conto e bonifico

1. Chiedere «Quanto ho sul conto?» o «Qual è il mio IBAN?» per consultare i dati del conto.
2. Scrivere «Mostrami la mia rubrica» per verificare che Francesco Rossi sia tra i beneficiari salvati.
3. Chiedere «Fai un bonifico di 25 euro a Francesco Rossi». Il riepilogo mostra il beneficiario, l’importo di 25 euro, la commissione di 1 euro e il totale di 26 euro.
4. Selezionare **Conferma bonifico** nel browser o rispondere `s` nel terminale. Dopo aver letto la ricevuta, chiedere «Mostrami gli ultimi tre movimenti» per ritrovare il bonifico.

Per provare l’annullamento, selezionare **Annulla** nel riepilogo oppure premere Invio al prompt di conferma della CLI. Per inviare un bonifico a un beneficiario fuori rubrica, indicare il nome completo e l’IBAN italiano completo.

### Cambio valuta

1. Chiedere «Qual è il cambio euro dollaro?» per vedere il tasso, la data e la fonte.
2. Proseguire con «E 100 dollari quanti euro sono?». Con il tasso del dataset demo, la conversione restituisce 90,91 euro.

Si possono fare conversioni in entrambi i versi tra l’euro e il dollaro statunitense (USD), la sterlina (GBP), il franco svizzero (CHF) e il dollaro canadese (CAD).

### Listino e investimenti

1. Chiedere «Quali azioni posso acquistare?» per vedere i prezzi sintetici in euro di Apple, NVIDIA e UniCredit.
2. Scrivere «Voglio acquistare 4 azioni UniCredit». Controllare il totale nel riepilogo e confermare l’acquisto.
3. Chiedere «Mostrami le mie azioni» per vedere la quantità e il controvalore in euro dei titoli in portafoglio.
4. Scrivere «Voglio vendere 100€ di azioni UniCredit». Al prezzo demo di 40 euro per azione, il riepilogo mostra una vendita di 2,5 azioni e un accredito di 100 euro. Confermare, poi consultare di nuovo il portafoglio per vedere la quantità residua.

Per provare un acquisto con un budget, scrivere «Vorrei comprare azioni Apple». Quando la chat chiede di indicare una quantità o un importo, rispondere «Per 100 euro». Il riepilogo mostra la frazione di azione acquistabile con il budget indicato. Gli ordini simulati sono senza commissioni.

## Configurazione e log

Il modello e i relativi parametri si impostano in `config.toml`. Il modello deve supportare il *tool calling* in Ollama, cioè saper indicare in un formato strutturato quale strumento usare e con quali parametri.

Per esempio, alla domanda «Quanto ho sul conto?» il modello può chiedere di usare lo strumento `get_balance`. L’harness verifica la richiesta, invoca lo strumento tramite MCP e mostra il saldo restituito dal servizio bancario.

I log di sessione si trovano in `logs/`.
