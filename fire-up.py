"""Prepara e avvia la demo da terminale o nel browser."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
WEB = ROOT / "frontend" / "web"


def install_if_changed(
    command: list[str],
    manifest: Path,
    stamp: Path,
    *,
    dependency_group: str,
    directory: Path = ROOT,
    snapshot: Callable[[Path], bytes] = Path.read_bytes,
) -> None:
    """Esegue un’installazione solo quando cambia lo stato delle dipendenze.

    Parametri:
        command: eseguibile e argomenti per l’installazione.
        manifest: file che descrive le dipendenze da installare.
        stamp: file locale usato per riconoscere l’ultima installazione riuscita.
        dependency_group: nome del gruppo di dipendenze da mostrare nel terminale.
        directory: directory di lavoro del comando, per impostazione predefinita la radice.
        snapshot: funzione che legge e, se necessario, normalizza manifest e stamp.
    Restituisce:
        None. Se lo stamp manca o differisce dal manifest, annuncia l’installazione
        nel terminale, esegue il comando e salva il nuovo stato dopo il successo.
        Gli errori di lettura, esecuzione e scrittura sono gestiti dal chiamante.
    """
    current = snapshot(manifest)
    try:
        installed = snapshot(stamp) if stamp.is_file() else None
    except ValueError:
        # Una copia incompleta non attesta un'installazione riuscita.
        installed = None
    if installed == current:
        return
    print(f"[Fire Up] Installazione delle dipendenze {dependency_group} del progetto.", flush=True)
    subprocess.run(command, cwd=directory, check=True)
    stamp.write_bytes(current)


def web_dependency_snapshot(path: Path) -> bytes:
    """Produce una rappresentazione confrontabile delle dipendenze npm.

    Parametri:
        path: lockfile npm o copia locale salvata dopo l’ultima installazione.
    Restituisce:
        JSON con chiavi ordinate che conserva le versioni e i metadati delle dipendenze.
        Esclude la versione dell’app perché cambiarla non richiede una reinstallazione.
        Non modifica il file. Un errore di lettura o un JSON invalido si propagano.
    """
    lock = json.loads(path.read_bytes())
    lock.pop("version", None)
    root_package = lock.get("packages", {}).get("")
    if root_package is not None:
        root_package.pop("version", None)
    return json.dumps(lock, sort_keys=True).encode()


def find_npm() -> str:
    """Verifica i prerequisiti web prima di scaricare modello e dipendenze.

    Cerca Node.js e npm nel PATH. npm usa il file npm.cmd su Windows.
    Restituisce il percorso di npm e avvisa se la versione di Node.js è fuori
    dall’intervallo previsto per il frontend. Solleva RuntimeError se manca
    uno dei programmi.
    """
    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if node is None or npm is None:
        raise RuntimeError(
            "Per la chat web installa Node.js con npm. È consigliata la versione 24 LTS."
        )
    release = subprocess.run(
        [node, "-p", "process.versions.node"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    version = release.stdout.strip()
    major, minor = map(int, version.split(".", 2)[:2])
    if not (major == 22 and minor >= 13 or major >= 24):
        print(
            f"Avviso: Node.js {version} potrebbe non compilare il frontend. "
            "La versione consigliata è Node.js 24 LTS.",
            file=sys.stderr,
        )
    return npm


def build_web(npm: str) -> None:
    """Prepara le dipendenze del frontend e genera il build statico di React.

    Parametri:
        npm: percorso dell’eseguibile npm già individuato per la piattaforma.
    Restituisce:
        None. Se necessario, npm ci ricrea node_modules dal lockfile, includendo
        TypeScript e Vite anche negli ambienti impostati per la produzione. Il build
        aggiorna dist. Se un comando fallisce, l’errore interrompe l’avvio del server.
    """
    # cwd evita di passare il percorso del progetto come argomento a npm.cmd su Windows.
    install_if_changed(
        [npm, "ci", "--include=dev", "--prefer-offline", "--no-audit"],
        WEB / "package-lock.json",
        WEB / "node_modules" / ".bank-chat-lock.json",
        dependency_group="web",
        directory=WEB,
        snapshot=web_dependency_snapshot,
    )
    print("[Fire Up] Compilazione dell'interfaccia web.", flush=True)
    subprocess.run([npm, "run", "build"], cwd=WEB, check=True)


def prepare_model() -> None:
    """Verifica che il modello di config.toml sia disponibile sul servizio Ollama.

    Legge dalla radice del progetto l’indirizzo HTTP(S) e il nome del modello.
    Restituisce None quando il modello è pronto. Se manca, chiede a Ollama di
    scaricarlo sul servizio configurato. Non avvia il servizio. Configurazione
    non valida, servizio non raggiungibile o download fallito interrompono l’avvio.
    """
    import tomllib

    ollama = shutil.which("ollama")
    if ollama is None:
        raise RuntimeError("Installa Ollama e rendi disponibile il comando ollama nel terminale.")

    with (ROOT / "config.toml").open("rb") as config:
        model = tomllib.load(config).get("model")
    if not isinstance(model, dict):
        raise ValueError("Il file config.toml deve contenere una sezione [model].")
    host, name = model.get("host"), model.get("name")
    if not isinstance(host, str):
        raise ValueError("Imposta model.host in config.toml con l’indirizzo HTTP(S) di Ollama.")
    address = urlsplit(host)
    if address.scheme not in {"http", "https"} or not address.hostname:
        raise ValueError("Imposta model.host in config.toml con l’indirizzo HTTP(S) di Ollama.")
    if (
        not isinstance(name, str)
        or not name
        or name.startswith("-")
        or any(c.isspace() for c in name)
    ):
        raise ValueError("Imposta model.name in config.toml con un nome di modello Ollama valido.")

    # Applica l’indirizzo solo ai comandi Ollama di questo avvio.
    env = {**os.environ, "OLLAMA_HOST": host}
    print(f"[Fire Up] Verifica della disponibilità del modello {name} in Ollama.", flush=True)
    if subprocess.run([ollama, "list"], env=env, stdout=subprocess.DEVNULL, timeout=15).returncode:
        raise RuntimeError("Apri Ollama oppure esegui ollama serve, poi rilancia lo script.")
    if subprocess.run([ollama, "show", name], env=env, capture_output=True, timeout=15).returncode:
        print(
            f"[Fire Up] Ollama sta scaricando il modello {name} per la chat. "
            "Il download può richiedere alcuni minuti. Attendi il completamento.",
            flush=True,
        )
        subprocess.run([ollama, "pull", name], env=env, check=True)


def prepare_python() -> Path:
    """Crea il venv locale se manca e verifica l’interprete prima di usare pip.

    Usa il Python che esegue Fire Up per creare .venv. Restituisce il percorso
    dell’interprete nella sottocartella prevista dal sistema operativo, dopo aver
    verificato la versione di Python e la presenza di pip. Un ambiente incompatibile
    o incompleto viene conservato e segnalato.
    """
    python = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not VENV.exists():
        print("[Fire Up] Creazione dell'ambiente virtuale Python (.venv).", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    try:
        valid = subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import importlib.util, sys; "
                "sys.exit(not (sys.version_info >= (3, 12) and sys.prefix != sys.base_prefix "
                "and importlib.util.find_spec('pip')))",
            ],
            capture_output=True,
            timeout=10,
        )
    except OSError as exc:
        raise RuntimeError("La .venv locale è incompleta. Rinominala e rilancia Fire Up.") from exc
    if valid.returncode:
        raise RuntimeError(
            "La .venv locale deve contenere Python 3.12 o successivo con pip. "
            "Rinominala e rilancia Fire Up."
        )
    return python


def main() -> None:
    """Interpreta le opzioni e avvia l’interfaccia da terminale o da browser.

    Legge --cli o --web-ui dalla riga di comando e usa la modalità web se non si
    specifica un’opzione. Prepara un ambiente Python locale, il modello e le
    dipendenze della modalità scelta. Genera il database solo se assente. In
    modalità web compila il frontend prima di avviare il server HTTP locale.
    Attende la chiusura dell’interfaccia e restituisce None. Gli errori dei
    prerequisiti e dei processi figlio interrompono l’avvio.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cli", dest="web", action="store_false", help="avvia la CLI")
    modes.add_argument("--web-ui", dest="web", action="store_true", help="avvia la chat web")
    parser.set_defaults(web=True)
    args = parser.parse_args()

    if sys.version_info < (3, 12):  # noqa: UP036 - Lo script può partire con il Python di sistema.
        raise RuntimeError("Serve Python 3.12 o successivo.")

    mode = "web" if args.web else "da terminale"
    print(f"[Fire Up] Preparazione della chat {mode}.", flush=True)
    npm = find_npm() if args.web else None
    python = prepare_python()
    prepare_model()
    manifest = ROOT / "pyproject.toml"
    web_stamp = VENV / "bank-chat-pyproject.toml"
    pip = [str(python), "-m", "pip", "install", "-e"]
    if args.web:
        install_if_changed([*pip, ".[web]"], manifest, web_stamp, dependency_group="Python")
    elif not web_stamp.is_file() or web_stamp.read_bytes() != manifest.read_bytes():
        # Le dipendenze web comprendono già quelle della CLI.
        install_if_changed(
            [*pip, "."], manifest, VENV / "bank-chat-cli-pyproject.toml", dependency_group="Python"
        )

    # Il seed pubblica il file completo senza sovrascrivere i dati esistenti.
    database = ROOT / "data" / "runtime" / "bank.sqlite3"
    db_args = ["--db", str(database)]
    if not database.is_file():
        print("[Fire Up] Creazione del database con i dati sintetici della demo.", flush=True)
        subprocess.run(
            [str(python), "-m", "bank_chat.backend.database.seed", *db_args], cwd=ROOT, check=True
        )

    if npm is not None:
        build_web(npm)
        print(
            "[Fire Up] Avvio del server web. Quando il server è pronto, "
            "apri http://127.0.0.1:8000 nel browser.",
            flush=True,
        )
    else:
        print("[Fire Up] Avvio della chat da terminale. Seleziona un profilo demo.", flush=True)
    module = "bank_chat.api.app" if args.web else "frontend.cli.app"
    subprocess.run([str(python), "-m", module, *db_args], cwd=ROOT, check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except subprocess.TimeoutExpired as exc:
        command = Path(exc.cmd[0]).name
        sys.exit(f"Avvio interrotto. {command} non ha risposto entro {exc.timeout:g} secondi.")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Avvio interrotto. Il comando precedente è uscito con codice {exc.returncode}.")
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        sys.exit(f"Impossibile avviare la demo. {exc}")
