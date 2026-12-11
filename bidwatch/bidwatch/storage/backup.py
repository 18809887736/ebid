"""每日备份(DATA-21):VACUUM INTO 到 runtime/backup/,保留 keep 份;当日已备则跳过(kv 记录)。

备份文件写出后立刻做完整性检查并清点公告数:能列出文件不等于能恢复。结果记在 kv
(last_backup_date / last_backup_error),doctor 与看门狗据此判断备份是否真的可用。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

from . import repo

_LAST_BACKUP_KEY = "last_backup_date"
_LAST_BACKUP_ERROR_KEY = "last_backup_error"
_FILE_RE = re.compile(r"^bidwatch-(\d{4}-\d{2}-\d{2})\.db$")
_TABLES = ("notices", "deliveries", "runs", "site_runs", "slots", "negcache", "site_health", "scan_seen", "kv")
MAX_BACKUP_AGE_DAYS = 2


class BackupError(RuntimeError):
    """备份文件不可用(写出失败或完整性检查未通过)。"""


def backup_daily(conn: sqlite3.Connection, db_path: Path, backup_dir: Path, keep: int = 14) -> Path | None:
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    if repo.kv_get(conn, _LAST_BACKUP_KEY) == today:
        return None
    target = backup_dir / f"bidwatch-{today}.db"
    live_notices = conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0]
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
        counts = verify_backup(target)
        if counts["notices"] != live_notices:
            raise BackupError(f"备份里的公告数({counts['notices']})与库里({live_notices})不一致")
    except Exception as e:
        repo.kv_set(conn, _LAST_BACKUP_ERROR_KEY, f"{today}: {type(e).__name__}: {e}"[:300])
        raise BackupError(f"{today} 的备份不可用: {e}") from e
    repo.kv_set(conn, _LAST_BACKUP_KEY, today)
    repo.kv_set(conn, _LAST_BACKUP_ERROR_KEY, "")
    _prune(backup_dir, keep)
    return target


def verify_backup(path: Path) -> dict[str, int]:
    """只读打开备份文件:完整性检查 + 各表行数;不可用则抛 BackupError。"""
    p = Path(path).resolve()
    if not p.exists():
        raise BackupError(f"备份文件不存在: {p.name}")
    try:
        conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as e:
        raise BackupError(f"备份文件打不开: {e}") from e
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise BackupError(f"完整性检查未通过: {str(integrity)[:120]}")
        counts: dict[str, int | None] = {}
        for table in _TABLES:
            try:
                counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:
                counts[table] = None   # 旧版本的备份没有后来新增的表:不算损坏,恢复时 init_schema 会补建
        return counts
    except sqlite3.Error as e:
        raise BackupError(f"备份文件不是完整的数据库: {e}") from e
    finally:
        conn.close()


def latest_backup(backup_dir: Path) -> Path | None:
    backup_dir = Path(backup_dir)
    if not backup_dir.exists():
        return None
    files = sorted((p for p in backup_dir.iterdir() if _FILE_RE.match(p.name)), key=lambda p: p.name)
    return files[-1] if files else None


def backup_age_days(backup_dir: Path, now: datetime | None = None) -> int | None:
    """最新备份距今几天;没有备份返回 None。"""
    latest = latest_backup(backup_dir)
    if latest is None:
        return None
    stamp = datetime.strptime(_FILE_RE.match(latest.name).group(1), "%Y-%m-%d")
    return ((now or datetime.now()).date() - stamp.date()).days


def _prune(backup_dir: Path, keep: int) -> None:
    files = sorted(
        (p for p in backup_dir.iterdir() if _FILE_RE.match(p.name)),
        key=lambda p: p.name,
    )
    for old in files[:-keep] if len(files) > keep else []:
        old.unlink(missing_ok=True)
