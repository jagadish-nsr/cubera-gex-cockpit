# -*- mode: python ; coding: utf-8 -*-
"""One-file Cubera GEX Cockpit. Run via scripts/build_executable.sh."""
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(root))

version = "0.0.0"
try:
    described = subprocess.check_output(
        ["git", "-C", str(root), "describe", "--tags", "--abbrev=0"],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    if described.startswith("v"):
        described = described[1:]
    if described:
        version = described
except (OSError, subprocess.CalledProcessError):
    pass
(root / "exe_pack" / "build_version.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")

datas = [
    (str(root / "app" / "static"), "app/static"),
    (str(root / "config"), "config"),
    (str(root / "data" / "muhurat_sessions.json"), "data"),
    (str(root / ".env.example"), "."),
]
guide_docs = [
    "docs/USER_GUIDE.md",
    "docs/orderflow-signals-guide.md",
    "docs/gamma-blast-research.md",
    "docs/gamma-blast-scoring-guide.md",
    "docs/wall-chase-momentum-guide.md",
    "docs/participant-oi.md",
    "docs/signal-efficiency-guide.md",
    "docs/data-dictionary-and-calculations.md",
    "docs/options-recommendation-strategies-guide.md",
    "docs/pre-post-market-and-recommendations-guide.md",
    "docs/options-analytics-guide.md",
    "docs/target-engine-guide.md",
    "docs/market-intelligence-guide.md",
    "docs/session-commentary-guide.md",
    "docs/decisive-go-playbook.md",
]
for rel in guide_docs:
    path = root / rel
    if path.is_file():
        datas.append((str(path), "docs"))

hidden = []
for package in ("app", "data", "analytics", "gex", "regime", "sentinel", "target_engine", "commentary"):
    hidden += collect_submodules(package)
hidden += [
    "build_version",
    "yaml",
    "dotenv",
    "pyarrow",
    "websockets",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
]

a = Analysis(
    [str(root / "exe_pack" / "cubera_entry.py")],
    pathex=[str(root), str(root / "exe_pack")],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(root / "exe_pack" / "pyi_rthook.py")],
    excludes=["tests", "pytest", "matplotlib", "tkinter", "crypto"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CuberaGEX",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
)
