# AI Harness Bank Chat

Prototipo universitario di un harness agentico con MCP in ambito bancario. La chat web e la CLI permettono di consultare conto, movimenti, commissioni ATM e cambi. I conti sono sintetici e il bonifico simulato richiede una conferma esplicita.

## Preparazione

Servono Python 3.12 e [Ollama](https://ollama.com/download). Su macOS basta aprire l’app Ollama. Per avviarlo da terminale, eseguire il comando seguente e lasciare aperta la finestra durante la demo. [Riferimento CLI di Ollama](https://docs.ollama.com/cli#start-ollama)

```sh
ollama serve
```

Con Ollama in esecuzione, aprire un secondo terminale nella cartella del progetto ed eseguire i comandi seguenti.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
ollama pull qwen2.5:3b
bank-chat-seed
```

Eseguire `bank-chat-seed` una sola volta per creare i due profili demo.

Per una demo già inizializzata, eseguire una volta `bank-chat-seed --upgrade` per aggiungere le rubriche e aggiornare le causali, conservando saldi e movimenti.

## Chat web

Con Node.js 24 LTS o successivo e il venv attivo, eseguire dalla radice del progetto i comandi seguenti.

```sh
python -m pip install -e '.[web]'
npm --prefix frontend/web ci
npm --prefix frontend/web run build
bank-chat-web
```

Aprire [http://127.0.0.1:8000](http://127.0.0.1:8000). Per avviare di nuovo la demo basta `bank-chat-web`, con Ollama in esecuzione.

## CLI

Con Ollama in esecuzione e il venv attivo, avviare `bank-chat` dalla radice del progetto. Usare `/aiuto` per i comandi e `/esci` per terminare.

Per provare un bonifico, scegliere il Conto Base e scrivere «Mostrami la mia rubrica», poi «Fai un bonifico di 25 euro a Francesco Rossi». Per un beneficiario fuori rubrica, indicare anche l’IBAN italiano completo. Il riepilogo mostra l’importo, la commissione e il totale prima della conferma.

Il modello e i suoi parametri si cambiano in `config.toml`. Il modello scelto deve supportare le chiamate a strumenti.
