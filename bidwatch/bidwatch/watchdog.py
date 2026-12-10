"""看门狗(RR-01,设计稿 §9.2):独立任务,只读本地库,桌面 toast 告警,不走邮件链路。

P0 仅实现「最近一轮检查」骨架;完整检查项(积压/双失败/站点连败/磁盘/ego 链接)在 P3。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from . import exitcodes, paths
from .storage import db, repo

log = logging.getLogger("bidwatch.watchdog")

STALL_AFTER = timedelta(hours=2.5)  # 设计稿 §9.2:距上个应完成槽位超 2.5h 视为停摆


def run_watchdog(now: datetime | None = None) -> int:
    now = now or datetime.now()
    paths.ensure_runtime_dirs()
    if not paths.DB_PATH.exists():
        log.warning("数据库不存在,监控从未运行过")
        # TODO(P3): toast「巡检未运行」
        return exitcodes.ALERT
    conn = db.connect(paths.DB_PATH)
    try:
        row = repo.last_ok_run(conn)
        if row is None:
            log.warning("没有任何成功轮次记录")
            return exitcodes.ALERT
        started = datetime.fromisoformat(row["started_at"])
        age = now - started
        if age > timedelta(hours=24):
            log.warning("最近成功轮次已是 %s(%.1f 小时前),疑似停摆", row["started_at"], age.total_seconds() / 3600)
            # TODO(P3): toast「巡检未运行」+ 24h 节流
            return exitcodes.ALERT
        log.info("看门狗正常:最近成功轮次 %s(%.1f 小时前)", row["started_at"], age.total_seconds() / 3600)
        return exitcodes.OK
    finally:
        conn.close()
