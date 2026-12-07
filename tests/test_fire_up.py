"""Verifica quando Fire Up riusa le dipendenze web installate."""

import json
import runpy
from pathlib import Path
from unittest.mock import patch


def test_web_install_ignores_only_project_version(tmp_path: Path) -> None:
    """Confronta due versioni del frontend e una modifica effettiva delle dipendenze.

    Usa la directory temporanea fornita da pytest per lockfile e copia locale.
    Sostituisce npm con un mock per verificare quando lo script lo invocherebbe.
    """
    launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "fire-up.py"))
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
        install_if_changed(["npm", "ci"], manifest, stamp, snapshot=snapshot)
        install.assert_not_called()

        lock["packages"]["node_modules/vite"]["version"] = "8.3.9"
        manifest.write_text(json.dumps(lock))
        install_if_changed(["npm", "ci"], manifest, stamp, snapshot=snapshot)
        install_if_changed(["npm", "ci"], manifest, stamp, snapshot=snapshot)
        install.assert_called_once()
