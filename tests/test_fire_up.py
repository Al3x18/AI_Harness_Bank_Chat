"""Verifica i prerequisiti e la preparazione delle dipendenze di Fire Up."""

import json
import os
import runpy
import venv
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "fire-up.py"


def test_web_install_ignores_only_project_version(tmp_path: Path) -> None:
    """Confronta due versioni del frontend e una modifica effettiva delle dipendenze.

    Usa la directory temporanea fornita da pytest per lockfile e copia locale.
    Sostituisce npm con un mock per verificare quando lo script lo invocherebbe.
    """
    launcher = runpy.run_path(str(LAUNCHER))
    install_if_changed = launcher["install_if_changed"]
    snapshot = launcher["web_dependency_snapshot"]
    manifest = tmp_path / "package-lock.json"
    stamp = tmp_path / "installed-lock.json"
    manifest.write_text(
        json.dumps(
            {
                "version": "0.0.1",
                "packages": {"": {"version": "0.0.1"}, "node_modules/vite": {"version": "8.3.8"}},
            }
        )
    )
    # Fire Up prima di questa modifica conservava una copia byte per byte.
    stamp.write_bytes(manifest.read_bytes())
    with patch("subprocess.run") as install:
        lock = json.loads(manifest.read_bytes())
        lock["version"] = lock["packages"][""]["version"] = "1.0.0"
        manifest.write_text(json.dumps(lock))
        install_if_changed(
            ["npm", "ci"], manifest, stamp, dependency_group="web", snapshot=snapshot
        )
        install.assert_not_called()

        lock["packages"]["node_modules/vite"]["version"] = "8.3.9"
        manifest.write_text(json.dumps(lock))
        install_if_changed(
            ["npm", "ci"], manifest, stamp, dependency_group="web", snapshot=snapshot
        )
        install_if_changed(
            ["npm", "ci"], manifest, stamp, dependency_group="web", snapshot=snapshot
        )
        install.assert_called_once()


def test_incomplete_venv_is_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Segnala un venv senza pip e conserva l’ambiente temporaneo già presente.

    Usa tmp_path per creare il venv e monkeypatch per farlo usare al launcher.
    Restituisce None. L’ambiente del progetto non viene modificato.
    """
    local_venv = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False).create(local_venv)
    prepare_python = runpy.run_path(str(LAUNCHER))["prepare_python"]
    monkeypatch.setitem(prepare_python.__globals__, "VENV", local_venv)

    with pytest.raises(RuntimeError, match="con pip"):
        prepare_python()
    assert (local_venv / "pyvenv.cfg").is_file()


def test_existing_venv_only_checks_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifica che un ambiente esistente venga riusato con il pip già presente.

    Usa tmp_path come ambiente e monkeypatch per indirizzarvi il launcher.
    Restituisce None e simula il controllo di Python con un mock.
    """
    python = tmp_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    prepare_python = runpy.run_path(str(LAUNCHER))["prepare_python"]
    monkeypatch.setitem(prepare_python.__globals__, "VENV", tmp_path)

    with patch("subprocess.run", return_value=CompletedProcess([], 0)) as run:
        assert prepare_python() == python

    run.assert_called_once()
    assert run.call_args.args[0][:3] == [str(python), "-I", "-c"]


@pytest.mark.parametrize(
    "version, warning",
    [("20.19.0", True), ("22.12.0", True), ("22.13.0", False), ("24.0.0", False)],
)
def test_node_version_is_advisory(
    version: str, warning: bool, capsys: pytest.CaptureFixture
) -> None:
    """Verifica che la versione di Node produca un avviso senza bloccare l’avvio.

    Usa version come risposta del comando simulato e warning come esito atteso.
    Restituisce None. Legge il messaggio sullo standard error tramite capsys.
    """
    find_npm = runpy.run_path(str(LAUNCHER))["find_npm"]
    with (
        patch("shutil.which", side_effect=["node", "npm"]),
        patch("subprocess.run", return_value=CompletedProcess([], 0, stdout=version)),
    ):
        assert find_npm() == "npm"
    assert (f"Node.js {version} potrebbe non compilare" in capsys.readouterr().err) == warning


def test_invalid_ollama_host_stops_before_running_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifica che un host di tipo errato venga rifiutato prima di usare Ollama.

    Usa un config.toml temporaneo in tmp_path e sostituisce la radice con monkeypatch.
    Restituisce None e controlla che non venga eseguito alcun processo esterno.
    """
    (tmp_path / "config.toml").write_text('[model]\nhost = 123\nname = "qwen2.5:3b"\n')
    prepare_model = runpy.run_path(str(LAUNCHER))["prepare_model"]
    monkeypatch.setitem(prepare_model.__globals__, "ROOT", tmp_path)
    with patch("shutil.which", return_value="ollama"), patch("subprocess.run") as run:
        with pytest.raises(ValueError, match="model.host"):
            prepare_model()
        run.assert_not_called()


def test_missing_model_uses_the_configured_ollama_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Verifica il download quando il servizio risponde e il modello è assente.

    Usa un config.toml temporaneo in tmp_path e sostituisce la radice con monkeypatch.
    Usa capsys per verificare che il messaggio preceda l’avvio del download.
    Restituisce None. Simula le risposte di Ollama senza avviare servizi o download.
    """
    host = "http://127.0.0.1:12345"
    (tmp_path / "config.toml").write_text(f'[model]\nhost = "{host}"\nname = "qwen2.5:3b"\n')
    prepare_model = runpy.run_path(str(LAUNCHER))["prepare_model"]
    monkeypatch.setitem(prepare_model.__globals__, "ROOT", tmp_path)
    replies = iter([CompletedProcess([], n) for n in (0, 1, 0)])

    def run_ollama(command: list[str], **_options: object) -> CompletedProcess:
        """Restituisce il prossimo esito simulato per command.

        Ignora le opzioni del processo e controlla il messaggio prima di simulare pull.
        """
        if command[1] == "pull":
            assert (
                "Ollama sta scaricando il modello qwen2.5:3b per la chat" in capsys.readouterr().out
            )
        return next(replies)

    with (
        patch("shutil.which", return_value="ollama"),
        patch("subprocess.run", side_effect=run_ollama) as run,
    ):
        prepare_model()

    probe, inspect, download = run.call_args_list
    assert probe.args[0] == ["ollama", "list"] and probe.kwargs["timeout"] == 15
    assert inspect.args[0] == ["ollama", "show", "qwen2.5:3b"] and inspect.kwargs["timeout"] == 15
    assert download.args[0] == ["ollama", "pull", "qwen2.5:3b"] and download.kwargs["check"]
    assert all(call.kwargs["env"]["OLLAMA_HOST"] == host for call in run.call_args_list)
