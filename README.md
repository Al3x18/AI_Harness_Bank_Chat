# AI Harness Bank Chat

Prototipo universitario di un harness agentico con MCP in ambito bancario. La demo da terminale permette di consultare il proprio conto, le commissioni ATM, le informazioni della banca e i cambi. Un bonifico simulato richiede una conferma esplicita. I conti e i dati sono sintetici.

## Avvio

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
bank-chat
```

Eseguire `bank-chat-seed` una sola volta per creare i due profili demo. All’avvio scegliere un profilo e scrivere, per esempio, «Quanto ho sul conto?». Usare `/aiuto` per i comandi e `/esci` per terminare.

Per provare il bonifico, scegliere il Conto Base e scrivere «Vorrei fare un bonifico di 50 euro a Mario Rossi IBAN IT83A0000000000000000000000». L’IBAN appartiene al dataset dimostrativo. La CLI mostra il totale e chiede la conferma.

Il modello e i suoi parametri si cambiano in `config.toml`. Il modello scelto deve supportare le chiamate a strumenti.
