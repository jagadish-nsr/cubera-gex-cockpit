"""Point a frozen one-file build at a durable folder beside the executable.

PyInstaller extracts the program into a temporary directory on every launch.
Code that resolves the repository from ``__file__`` would otherwise write
journals, logs, and the Dhan token into that temporary directory. This module
copies the bundled read-only data into the folder that contains the executable,
then replaces the extracted ``data`` and ``logs`` directories with links to that
folder.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

# Captured rows and caches are created at runtime. Never seed them from a build.
_SKIP_SEED = {"journal", ".cache"}


def prepare(home: Path, bundle: Path) -> None:
    """Make ``bundle/data`` and ``bundle/logs`` persist under ``home``."""
    home.mkdir(parents=True, exist_ok=True)
    home = home.resolve()
    bundle = bundle.resolve()
    os.chdir(home)
    data_home = home / "data"
    logs_home = home / "logs"
    data_home.mkdir(parents=True, exist_ok=True)
    (data_home / "journal").mkdir(parents=True, exist_ok=True)
    logs_home.mkdir(parents=True, exist_ok=True)

    example = bundle / ".env.example"
    env_file = home / ".env"
    if not env_file.exists() and example.is_file():
        shutil.copy2(example, env_file)

    bundle_data = bundle / "data"
    _seed_readonly(bundle_data, data_home)
    _replace_with_link(bundle_data, data_home)
    _replace_with_link(bundle / "logs", logs_home)


def prepare_frozen() -> None:
    """No-op unless this process is a PyInstaller executable."""
    if not getattr(sys, "frozen", False):
        return
    bundle = getattr(sys, "_MEIPASS", None)
    if not bundle:
        return
    prepare(Path(sys.executable).resolve().parent, Path(bundle))


def _seed_readonly(bundle_data: Path, data_home: Path) -> None:
    if not bundle_data.is_dir() or bundle_data.is_symlink():
        return
    for src in bundle_data.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(bundle_data)
        if rel.parts and rel.parts[0] in _SKIP_SEED:
            continue
        dest = data_home / rel
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)


def _replace_with_link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if link.is_symlink():
        link.unlink()
    elif link.exists():
        if link.is_dir():
            shutil.rmtree(link)
        else:
            link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # A directory junction does not need an administrator.
        subprocess.check_call(["cmd", "/c", "mklink", "/J", str(link), str(target)])
        return
    link.symlink_to(target, target_is_directory=True)
