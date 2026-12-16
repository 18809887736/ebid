"""一次性数据迁移(Q-10/设计稿 §6):

- v2.1 `legacy/ebid-monitor/data/ebid.db` 的 12 条待发(notified_at IS NULL)→ 新库 pending;首封邮件发出前由用户过目。
- v1 `legacy/old/data/seen.json` 的 63 条已通知 → 新库 notified(去重键用规范标题哈希,与 FR-12 跨度过滤共同防重复)。
华电旧行 notice_type 是采购类别(货物/服务/工程,DATA-07 口径问题),统一映射为 非招标公告。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import repo

_SITE_NAME_MAP = {
    "中国华电集团电子商务平台": "chdtp",
    "华电": "chdtp",
    "国能E招": "chnenergy",
    "国家能源": "chnenergy",
    "犀维": "cweme",
    "大唐": "cweme",
}

_GOODS_TYPES = {"货物", "服务", "工程", "货物类", "服务类", "工程类"}


def _site_code(name_or_code: str) -> str:
    s = str(name_or_code or "")
    if s in ("chnenergy", "cweme", "chdtp", "sgcc", "sgcc_etp", "cdt_portal", "espic", "chng", "neep"):
        return s
    for k, v in _SITE_NAME_MAP.items():
        if k in s:
            return v
    return "legacy"


def _native_from_old_key(key: str) -> str | None:
    """旧 dedupe_key 形如 site_类型_hash → 取末段 hash 作为 native_id。"""
    parts = str(key or "").split("_")
    return parts[-1] if len(parts) >= 3 else None


def migrate_legacy_db(legacy_path: Path, conn: sqlite3.Connection, dry_run: bool = False) -> dict:
    stats = {"pending": 0, "skipped_notified": 0, "skipped_dup": 0}
    src = sqlite3.connect(f"file:{Path(legacy_path).as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        rows = src.execute("SELECT * FROM notices").fetchall()
    finally:
        src.close()
    for r in rows:
        if r["notified_at"]:
            stats["skipped_notified"] += 1
            continue
        site = _site_code(r["site"])
        notice_type = "非招标公告" if str(r["notice_type"] or "") in _GOODS_TYPES else str(r["notice_type"] or "招标公告")
        native = _native_from_old_key(r["dedupe_key"])
        key = repo.make_dedup_key(site, notice_type, native, r["title"], r["pub_date"] or "")
        if repo.notice_exists(conn, key):
            stats["skipped_dup"] += 1
            continue
        stats["pending"] += 1
        if not dry_run:
            repo.save_notice(conn, site=site, notice_type=notice_type, native_id=native,
                             title=r["title"], url=r["url"], pub_date=r["pub_date"] or None,
                             deadline=r["deadline"] or None, status="pending")
    return stats


def migrate_v1_seen(seen_path: Path, conn: sqlite3.Connection, dry_run: bool = False) -> dict:
    stats = {"notified": 0, "skipped_dup": 0}
    data = json.loads(Path(seen_path).read_text(encoding="utf-8"))
    for md5, item in data.items():
        site = _site_code(item.get("site", ""))
        title = str(item.get("title") or "").strip()
        pub_date = str(item.get("date") or "")[:10] or None
        key = repo.make_dedup_key(site, "招标公告", None, title, pub_date or "")
        if repo.notice_exists(conn, key):
            stats["skipped_dup"] += 1
            continue
        stats["notified"] += 1
        if not dry_run:
            repo.save_notice(conn, site=site, notice_type="招标公告", native_id=None,
                             title=title, url="", pub_date=pub_date,
                             status="notified", matched_by="v1迁移")
    return stats
