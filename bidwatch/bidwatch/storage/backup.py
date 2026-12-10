"""每日备份(DATA-21):VACUUM INTO 到 runtime/backup/,保留 keep 份;当日已备则跳过(kv 记录)。"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

from . import repo

_LAST_BACKUP_KEY = "last_backup_date"
_FILE_RE = re.compile(r"^bidwatch-(\d{4}-\d{2}-\d{2})\.db$")


def backup_daily(conn: sqlite3.Connection, db_path: Path, backup_dir: Path, keep: int = 14) -> Path | None:
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    if repo.kv_get(conn, _LAST_BACKUP_KEY) == today:
        return None
    target = backup_dir / f"bidwatch-{today}.db"
    conn.execute("VACUUM INTO ?", (str(target),))
    repo.kv_set(conn, _LAST_BACKUP_KEY, today)
    _prune(backup_dir, keep)
    return target


def _prune(backup_dir: Path, keep: int) -> None:
    files = sorted(
        (p for p in backup_dir.iterdir() if _FILE_RE.match(p.name)),
        key=lambda p: p.name,
    )
    for old in files[:-keep] if len(files) > keep else []:
        old.unlink(missing_ok=True)
