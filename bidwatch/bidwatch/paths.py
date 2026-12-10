"""路径约定(设计稿 §12):包根=bidwatch/,运行时数据在 runtime/(gitignore)。"""

from __future__ import annotations

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent      # C:\work\ebid\bidwatch
RUNTIME_DIR = PACKAGE_ROOT / "runtime"
DB_PATH = RUNTIME_DIR / "bidwatch.db"
LOCK_PATH = RUNTIME_DIR / "lock"
LOG_DIR = RUNTIME_DIR / "logs"
BACKUP_DIR = RUNTIME_DIR / "backup"
SPOOL_DIR = RUNTIME_DIR / "spool"
CONFIG_PATH = PACKAGE_ROOT / "config.yaml"


def ensure_runtime_dirs() -> None:
    for d in (RUNTIME_DIR, LOG_DIR, BACKUP_DIR, SPOOL_DIR):
        d.mkdir(parents=True, exist_ok=True)
