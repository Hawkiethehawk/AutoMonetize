"""Static zero-hardcoding & public-readiness guard (D1).

Contains ONLY generic structural security/hygiene patterns safe for a public repository.
Teams can place private organization-specific rules (one `label<TAB>regex` per line)
in gitignored `config/forbidden_patterns.txt`, which this test loads automatically.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = [
    REPO_ROOT / "src",
    REPO_ROOT / "config.example",
    REPO_ROOT / "references",
    REPO_ROOT / "skills",
    REPO_ROOT / "webui" / "src",
    REPO_ROOT / "docs",
    REPO_ROOT / "README.md",
    REPO_ROOT / "AGENTS.md",
]
SCAN_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".toml", ".md", ".txt", ".ts", ".tsx", ".css", ".html"}

GENERIC_FORBIDDEN_PATTERNS: list[tuple[str, str]] = [
    ("personal Windows drive path", r"[A-Za-z]:[\\/]+(?:Users|Desktop|Documents)[\\/]+"),
    ("hardcoded whitelist symbol", r"\bMAX_V5_PRODUCT_IDS\b"),
    ("private key header", r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ("GitHub PAT token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    ("API key prefix", r"\bAIza[0-9A-Za-z\-_]{35}\b"),
]

# Real publisher IDs: allow only placeholder pub-0000000000000000 or pub-1234567890123456.
REAL_PUB_ID_RE = re.compile(r"\bpub-(?!0{16}\b)\d{16}\b")
PLACEHOLDER_EXEMPT_PUBS = {"pub-1234567890123456"}


def _load_local_extra_patterns() -> list[tuple[str, str]]:
    extra_file = REPO_ROOT / "config" / "forbidden_patterns.txt"
    if not extra_file.is_file():
        return []
    items: list[tuple[str, str]] = []
    for raw_line in extra_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" not in line:
            continue
        label, pattern = line.split("\t", 1)
        items.append((label.strip(), pattern.strip()))
    return items


def _iter_files() -> list[Path]:
    files: list[Path] = []
    for base in SCAN_DIRS:
        if not base.exists():
            continue
        if base.is_file():
            if base.suffix.lower() in SCAN_SUFFIXES:
                files.append(base)
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.suffix.lower() in SCAN_SUFFIXES:
                files.append(path)
    return sorted(files)


def test_zero_hardcoded_business_literals() -> None:
    violations: list[str] = []
    all_patterns = GENERIC_FORBIDDEN_PATTERNS + _load_local_extra_patterns()
    compiled = [(label, re.compile(pattern)) for label, pattern in all_patterns]

    for path in _iter_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(REPO_ROOT)
        for label, rx in compiled:
            match = rx.search(text)
            if match:
                violations.append(f"{rel}: forbidden [{label}] matched {match.group(0)!r}")
        for match in REAL_PUB_ID_RE.finditer(text):
            val = match.group(0)
            if val not in PLACEHOLDER_EXEMPT_PUBS:
                violations.append(f"{rel}: real-looking AdMob publisher ID {val!r}")

    assert not violations, "Hardcoding violations found:\n" + "\n".join(violations)
