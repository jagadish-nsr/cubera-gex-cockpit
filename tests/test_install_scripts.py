"""Install entry points: help/usage fail before touching a venv, and launchers pick .venv."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _bash(script: str, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        ["bash", "-c", script],
        cwd=cwd,
        env=merged,
        text=True,
        capture_output=True,
        check=False,
    )


def test_install_macos_help_and_unknown_flag_do_not_create_a_venv(tmp_path: Path):
    # --help / a bad flag are parsed before any interpreter or .venv work.
    # Run against the real script; those paths must not write into the repo.
    venv = ROOT / ".venv"
    before = venv.exists()
    help_run = subprocess.run(
        ["bash", str(ROOT / "install_macos.sh"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert help_run.returncode == 0
    assert "--recreate" in help_run.stdout
    assert "--no-schedule" in help_run.stdout
    assert ".venv" not in {p.name for p in tmp_path.iterdir()}
    assert venv.exists() is before

    bad = subprocess.run(
        ["bash", str(ROOT / "install_macos.sh"), "--nope"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "Unknown argument" in bad.stderr
    assert venv.exists() is before


def test_install_macos_script_parses():
    parsed = subprocess.run(
        ["bash", "-n", str(ROOT / "install_macos.sh")],
        text=True,
        capture_output=True,
        check=False,
    )
    assert parsed.returncode == 0, parsed.stderr


def test_use_venv_prefers_project_interpreter_then_override_then_python3(tmp_path: Path):
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    interpreter = venv_bin / "python"
    interpreter.write_text("#!/bin/sh\n")
    interpreter.chmod(0o755)
    source = ROOT / "scripts" / "use_venv.sh"

    picked = _bash(f'source "{source}"; printf "%s" "$PYTHON"', tmp_path)
    assert picked.returncode == 0, picked.stderr
    assert picked.stdout == ".venv/bin/python"

    override = tmp_path / "other-python"
    override.write_text("#!/bin/sh\n")
    override.chmod(0o755)
    forced = _bash(
        f'source "{source}"; printf "%s" "$PYTHON"',
        tmp_path,
        env={"CUBERA_PYTHON": str(override)},
    )
    assert forced.returncode == 0, forced.stderr
    assert forced.stdout == str(override)


def test_use_venv_falls_back_to_python3_when_no_venv_exists(tmp_path: Path):
    source = ROOT / "scripts" / "use_venv.sh"
    picked = _bash(f'source "{source}"; printf "%s" "$PYTHON"', tmp_path)
    assert picked.returncode == 0, picked.stderr
    assert picked.stdout == "python3"


def test_windows_use_venv_bat_names_the_venv_interpreter():
    text = (ROOT / "scripts" / "use_venv.bat").read_text(encoding="utf-8")
    assert ".venv\\Scripts\\python.exe" in text
    assert "CUBERA_PYTHON" in text
    # setlocal would discard PY when this file returns to the caller.
    assert not any(line.lower().startswith("setlocal") for line in text.splitlines())
