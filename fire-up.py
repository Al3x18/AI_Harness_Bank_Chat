"""Prepara e avvia la demo da terminale o nel browser."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
WEB = ROOT / "frontend" / "web"


def install_if_changed(
    command: list[str],
    manifest: Path,
    stamp: Path,
    *,
    snapshot: Callable[[Path], bytes] = Path.read_bytes,
) -> None:
    """Riutilizza le dipendenze finché il file che le descrive resta uguale.

    Parametri:
        command: comando di installazione come lista di argomenti, senza shell intermedia.
        manifest: file che descrive le dipendenze richieste.
        stamp: copia dell’ultimo manifest installato con successo, usata come confronto.
        snapshot: rappresentazione del manifest da confrontare e conservare nello stamp.
    Effetti:
        Esegue il comando solo se il contenuto è cambiato e aggiorna stamp dopo il successo.
        Restituisce None; errori di filesystem o installazione si propagano al chiamante.
    """
    current = snapshot(manifest)
    try:
        installed = snapshot(stamp) if stamp.is_file() else None
    except ValueError:
        # Una copia incompleta non attesta un'installazione riuscita.
        installed = None
    if installed == current:
        return
    subprocess.run(command, cwd=ROOT, check=True)
    stamp.write_bytes(current)


def web_dependency_snapshot(path: Path) -> bytes:
    """Confronta le dipendenze npm ignorando la versione del pacchetto radice.

    Path è il lockfile attuale o la copia dell'ultima installazione riuscita.
    Restituisce una rappresentazione JSON stabile. Conserva le versioni e tutti
    i metadati dei pacchetti installati. Gli errori di lettura si propagano.
    """
    lock = json.loads(path.read_bytes())
    lock.pop("version", None)
    root_package = lock.get("packages", {}).get("")
    if root_package is not None:
        root_package.pop("version", None)
    return json.dumps(lock, sort_keys=True).encode()


def build_web() -> None:
    """Installa le dipendenze JavaScript e compila l’interfaccia React.

    Non riceve parametri: usa la cartella WEB del progetto.
    Installa le dipendenze se cambia il lockfile, a parte la versione del progetto,
    e ricompila React con npm.
    Restituisce None; RuntimeError segnala npm assente, mentre gli errori dei comandi
    interrompono l’avvio. Non avvia un secondo server di sviluppo frontend.
    """
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if npm is None:
        raise RuntimeError("Installa Node.js con npm. È consigliata la versione 24 LTS.")
    install_if_changed(
        [npm, "--prefix", str(WEB), "ci", "--prefer-offline", "--no-audit"],
        WEB / "package-lock.json",
        WEB / "node_modules" / ".bank-chat-lock.json",
        snapshot=web_dependency_snapshot,
    )
    subprocess.run([npm, "--prefix", str(WEB), "run", "build"], cwd=ROOT, check=True)


def prepare_model() -> None:
    """Verifica il servizio Ollama e scarica il modello configurato se manca.

    Non riceve parametri: legge host e nome del modello da config.toml nella radice.
    Verifica il servizio Ollama e scarica il modello se non è disponibile.
    Restituisce None; segnala un errore se Ollama manca o il servizio non risponde.
    Non avvia autonomamente il servizio e non modifica la configurazione.
    """
    import tomllib

    ollama = shutil.which("ollama")
    if ollama is None:
        raise RuntimeError("Installa Ollama e rendi disponibile il comando ollama nel terminale.")

    with (ROOT / "config.toml").open("rb") as config:
        model = tomllib.load(config)["model"]
    env = {**os.environ, "OLLAMA_HOST": model["host"]}
    if subprocess.run([ollama, "list"], env=env, stdout=subprocess.DEVNULL).returncode:
        raise RuntimeError("Apri Ollama oppure esegui ollama serve, poi rilancia lo script.")
    if subprocess.run([ollama, "show", model["name"]], env=env, capture_output=True).returncode:
        subprocess.run([ollama, "pull", model["name"]], env=env, check=True)


def main() -> None:
    """Prepara le risorse condivise e avvia l’interfaccia scelta.

    Non riceve parametri Python: legge --cli oppure --web-ui dalla riga di comando.
    La modalità predefinita è web. Prepara modello, venv, dipendenze e database
    se assente, poi avvia l’interfaccia scelta usando il Python del venv.
    Attende la chiusura dell’applicazione e restituisce None; gli errori vengono
    gestiti nel blocco finale dello script. Il database esistente viene conservato.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cli", dest="web", action="store_false", help="avvia la CLI")
    modes.add_argument("--web-ui", dest="web", action="store_true", help="avvia la chat web")
    parser.set_defaults(web=True)
    args = parser.parse_args()

    if sys.version_info < (3, 12):  # noqa: UP036 - Lo script può partire con il Python di sistema.
        raise RuntimeError("Serve Python 3.12 o successivo.")

    prepare_model()
    python = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    manifest = ROOT / "pyproject.toml"
    web_stamp = VENV / "bank-chat-pyproject.toml"
    pip = [str(python), "-m", "pip", "install", "-e"]
    if args.web:
        install_if_changed([*pip, ".[web]"], manifest, web_stamp)
    elif not web_stamp.is_file() or web_stamp.read_bytes() != manifest.read_bytes():
        # Le dipendenze web comprendono già quelle della CLI.
        install_if_changed([*pip, "."], manifest, VENV / "bank-chat-cli-pyproject.toml")

    # Il seed pubblica il file completo senza sovrascrivere i dati esistenti.
    database = ROOT / "data" / "runtime" / "bank.sqlite3"
    db_args = ["--db", str(database)]
    if not database.is_file():
        subprocess.run(
            [str(python), "-m", "bank_chat.backend.database.seed", *db_args], cwd=ROOT, check=True
        )

    if args.web:
        build_web()
    module = "bank_chat.api.app" if args.web else "frontend.cli.app"
    subprocess.run([str(python), "-m", module, *db_args], cwd=ROOT, check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Avvio interrotto. Il comando precedente è uscito con codice {exc.returncode}.")
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        sys.exit(f"Impossibile avviare la demo. {exc}")
