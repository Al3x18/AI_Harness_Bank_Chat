# AI Harness Bank Chat

Prototipo per una tesi triennale in Informatica. Un assistente per l’home banking permette di consultare saldo, IBAN del conto, movimenti, rubrica, commissioni ATM, tassi di cambio, listino e portafoglio azioni. I dati sono sintetici. Bonifici, acquisti e vendite simulati richiedono una conferma esplicita. La ricevuta mostra il saldo dopo l’operazione.

La demo si usa da terminale o dal browser. Entrambe le interfacce usano lo stesso harness, che invoca gli strumenti bancari esposti da FastMCP. FastAPI serve la chat React e SQLite conserva i dati della demo.

## Prerequisiti

- Python 3.12 o successivo e [Ollama](https://ollama.com/download).
- Per la chat web, Node.js con npm. È consigliato Node.js 24 LTS.
- Una connessione Internet al primo avvio, per scaricare le dipendenze e il modello.

Aprire Ollama. In alternativa, eseguire `ollama serve` in un terminale e lasciarlo aperto. Eseguire i comandi che seguono dalla radice del progetto, in un secondo terminale.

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

Eseguire `bank-chat-seed` solo al primo avvio. SQLite salva il database in `data/runtime/bank.sqlite3`. Per aggiornare un database demo precedente, eseguire `bank-chat-seed --upgrade` nel venv. L’aggiornamento conserva saldi e bonifici.

### CLI

Con `.venv` attivo e Ollama in esecuzione, avviare la CLI.

```sh
bank-chat
```

### Chat web

Con `.venv` attivo e Ollama in esecuzione, installare le dipendenze web, compilare React e avviare il server.

```sh
python -m pip install -e ".[web]"
npm --prefix frontend/web ci
npm --prefix frontend/web run build
bank-chat-web
```

Aprire [http://127.0.0.1:8000](http://127.0.0.1:8000). Ai lanci successivi basta `bank-chat-web` con Ollama in esecuzione e il venv attivo. Ripetere la compilazione se cambia la UI.

## Avvio rapido con Fire Up

Con Ollama in esecuzione, scegliere una delle due modalità. Per la chat da terminale usare il comando seguente.

```sh
python3 fire-up.py --cli
```

Per la chat nel browser, avviare il server web.

```sh
python3 fire-up.py --web-ui
```

Su Windows usare `py -3.12 fire-up.py --cli` o `py -3.12 fire-up.py --web-ui`.

Lo script crea `.venv` se manca, installa le dipendenze della modalità scelta, scarica il modello configurato se assente e crea il database sintetico al primo avvio. `--cli` apre il prompt del cliente. `--web-ui` compila React e avvia il server su [http://127.0.0.1:8000](http://127.0.0.1:8000). Senza opzioni si avvia la chat web. `-h` mostra le opzioni.

Ai lanci successivi vengono riutilizzati i dati già salvati. Per abilitare i nuovi cambi e il catalogo azioni in un database creato in precedenza, eseguire `bank-chat-seed --upgrade` nel venv. Per uscire dalla CLI usare `/esci`. Per fermare il server web usare `Ctrl+C`.

## Provare la demo

Nella chat web, la selezione del conto mostra saldo iniziale e commissioni per bonifici e prelievi presso altre banche. Il pulsante «Aiuto» invia una domanda al modello per ottenere una guida con esempi basati sugli strumenti MCP disponibili nella sessione.

Selezionare il Conto Base. Per consultare i dati, provare «Quanto ho sul conto?», «Qual è il mio IBAN?» o «Mostrami la mia rubrica». Per provare una scrittura, chiedere «Fai un bonifico di 25 euro a Francesco Rossi» e controllare il riepilogo prima di confermare. Per un beneficiario fuori rubrica, indicare anche l’IBAN italiano completo.

Il modello e i suoi parametri si cambiano in `config.toml`. Il modello scelto deve supportare le chiamate a strumenti. I log di sessione sono in `logs/`.

Il dataset offre tassi sintetici tra euro e dollaro USA (USD), sterlina (GBP), franco svizzero (CHF) e dollaro canadese (CAD), in entrambi i versi.

Per consultare il listino chiedere «Quali azioni posso acquistare?». Il catalogo include Apple, NVIDIA e UniCredit con prezzi sintetici in euro. «Voglio 100€ in azioni Apple» calcola la quantità frazionaria fino a sei decimali. «Voglio acquistare 5 azioni Apple» calcola il totale per cinque azioni. La simulazione addebita il totale in euro senza commissioni dopo la conferma. Con saldo insufficiente l’ordine viene rifiutato.

La chat conserva fino a quattro consultazioni recenti, compreso il listino. L’acquisto può iniziare con «Vorrei comprare azioni Apple». Quando la chat chiede l’importo, rispondere «Per 100 euro» per ottenere il riepilogo da confermare.

Chiedere «Mostrami le mie azioni» per vedere le quantità possedute e il controvalore di ciascun titolo al prezzo sintetico del listino. Dopo aver acquistato azioni UniCredit, provare «Voglio vendere 100€ di azioni UniCredit» oppure «Voglio vendere 4 azioni UniCredit». La chat mostra quantità e accredito prima della conferma. La vendita è senza commissioni e viene rifiutata se il portafoglio contiene meno azioni o un valore inferiore a quello richiesto.
