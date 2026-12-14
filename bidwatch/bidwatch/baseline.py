"""首次运行基线(FR-35/RR-12):notices 空表的首轮只建档不发信,命中全部记 baselined,至多一封激活摘要。"""

from __future__ import annotations

import sqlite3

from .storage import repo


def is_first_run_for(conn: sqlite3.Connection, site: str) -> bool:
    """该站是否处于首轮基线:还没有任何公告,且从来没有成功采集过。

    按站点判断而不是按整库判断:某个站首轮失败(或那一轮只跑了单站)时,它接下来的第一次成功轮
    仍是基线轮,存量命中不会因为别的站先跑成功而被当成新公告发出去(FR-35)。
    """
    health = repo.health_get(conn, site)
    done_before = health is not None and health["last_ok_at"] is not None
    return not done_before and conn.execute(
        "SELECT COUNT(*) FROM notices WHERE site=?", (site,)).fetchone()[0] == 0


def apply_baseline(conn: sqlite3.Connection, items: list[dict]) -> int:
    """基线建档:全部记 baselined(不出现在待发队列);返回建档数。"""
    saved = 0
    for it in items:
        repo.save_notice(
            conn, site=it["site"], notice_type=it["notice_type"], native_id=it["native_id"],
            title=it["title"], url=it["url"], pub_date=it.get("pub_date"),
            deadline=it.get("deadline"), purchaser=it.get("purchaser"),
            search_hit=it.get("search_hit", False), matched_by=it.get("matched_by"),
            status="baselined", content=it.get("content"),
        )
        saved += 1
    repo.kv_set(conn, "baseline_done", "1")
    return saved
