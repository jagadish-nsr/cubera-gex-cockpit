"""What may leave this machine. Source files are allowlisted by type and path; text is scanned
for secrets before any prompt is sent. Databases, journals, `.env` and the Dhan token are
never read for a prompt."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Tuple

MAX_FILE_BYTES = 60_000
ALLOWED_SUFFIXES = (".py", ".js", ".html", ".css", ".sh", ".md", ".yaml", ".yml")
# Directory prefixes and file names that never go into a prompt. `data/` is also a Python source
# package (`data/dhan.py`, `data/dhan_live.py`, etc.), so we block runtime subdirs and dotfiles under `data/`.
BLOCKED_PREFIXES = ("data/journal/", "data/.cache/", "data/fixtures/", "logs/", ".git/", ".venv/", "node_modules/", "crypto/", ".cursor/")
BLOCKED_NAMES = (".env", ".dhan_token", "dhan_token", ".dhan_client_id", "dhan_client_id", "id_rsa", "credentials.json")

_SECRETS = (
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),                # JWT
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.=]{12,}"),
    re.compile(r"(?i)\b(access[-_ ]?token|token|api[-_ ]?key|secret|password|client[-_ ]?id)\b(\s*[:=]\s*)[\"']?[A-Za-z0-9_\-\.]{8,}[\"']?"),
    re.compile(r"bot\d{6,}:[A-Za-z0-9_\-]{20,}"),                                              # Telegram
    re.compile(r"\b(?:sk|pk|key|cursor)_[A-Za-z0-9]{20,}\b"),                                  # vendor-style keys
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class Blocked(Exception):
    """A file or text may not be sent to a provider."""


def scan(text: str) -> Tuple[str, int]:
    """Return (redacted text, number of redactions). The matched secret itself is never logged."""
    count = 0

    def sub(_m):
        nonlocal count
        count += 1
        return "[REDACTED]"

    out = text
    for pat in _SECRETS:
        out = pat.sub(sub, out)
    return out, count


def is_blocked_path(rel: str) -> bool:
    p = rel.replace("\\", "/").lstrip("./")
    if p.startswith("/") or ".." in p.split("/"):
        return True
    name = p.rsplit("/", 1)[-1]
    if p.startswith("data/") and name.startswith("."):
        return True
    return p.startswith(BLOCKED_PREFIXES) or name in BLOCKED_NAMES or name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".pem", ".key"))


def read_source(root: Path, rel: str) -> str:
    """Read one allowlisted source file under ``root`` for a prompt, or raise Blocked."""
    if is_blocked_path(rel):
        raise Blocked(f"{rel}: path may not be sent to a provider")
    if not rel.endswith(ALLOWED_SUFFIXES):
        raise Blocked(f"{rel}: file type is not allowlisted")
    path = (Path(root) / rel).resolve()
    if Path(root).resolve() not in path.parents:
        raise Blocked(f"{rel}: escapes the repository")
    if not path.is_file():
        raise Blocked(f"{rel}: not a file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise Blocked(f"{rel}: larger than {MAX_FILE_BYTES} bytes")
    return path.read_text(errors="replace")
