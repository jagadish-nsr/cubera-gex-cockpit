"""The one-file build keeps journals beside the executable, not in the extract dir."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from exe_pack.frozen_paths import prepare


def test_prepare_links_bundle_data_and_logs_at_the_home_folder(tmp_path: Path):
    home = tmp_path / "home"
    bundle = tmp_path / "bundle"
    (bundle / "data").mkdir(parents=True)
    (bundle / "data" / "muhurat_sessions.json").write_text('{"sessions": []}', encoding="utf-8")
    (bundle / "data" / "journal" / "secret.csv").parent.mkdir()
    (bundle / "data" / "journal" / "secret.csv").write_text("nope\n", encoding="utf-8")
    (bundle / ".env.example").write_text("DATA_SOURCE=auto\n", encoding="utf-8")
    previous = Path.cwd()
    try:
        prepare(home, bundle)
        assert (home / ".env").read_text(encoding="utf-8") == "DATA_SOURCE=auto\n"
        assert (home / "data" / "muhurat_sessions.json").is_file()
        assert not (home / "data" / "journal" / "secret.csv").exists()
        assert (bundle / "data").is_symlink()
        assert (bundle / "data").resolve() == (home / "data").resolve()
        assert (bundle / "logs").resolve() == (home / "logs").resolve()
        (bundle / "data" / "journal" / "live.txt").write_text("kept\n", encoding="utf-8")
        assert (home / "data" / "journal" / "live.txt").read_text(encoding="utf-8") == "kept\n"
        # A second launch must not wipe the home copy.
        (home / "data" / "muhurat_sessions.json").write_text('{"sessions": ["kept"]}', encoding="utf-8")
        prepare(home, bundle)
        assert "kept" in (home / "data" / "muhurat_sessions.json").read_text(encoding="utf-8")
    finally:
        os.chdir(previous)


def test_frozen_restart_drops_the_duplicate_executable_argument(monkeypatch):
    from app.event_loop_watchdog import _default_restart

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["/tmp/CuberaGEX", "--port", "8640"])
    monkeypatch.setattr(os, "write", lambda fd, data: len(data))
    replaced = []
    monkeypatch.setattr(os, "execv", lambda exe, argv: replaced.append((exe, argv)))
    monkeypatch.setattr("app.obs.event", lambda *args, **kwargs: None)

    _default_restart()

    assert replaced == [(sys.executable, [sys.executable, "--port", "8640"])]
