"""看门狗(RR-01,设计稿 §9.2):独立任务,只读本地库与文件系统,桌面 toast 告警,24h 节流。

检查项:停摆 / 待发积压(>24h)/ 邮件双失败 / 站点连败 / 磁盘与 ego 环境。
绝不依赖采集与邮件链路;自身异常只记日志不影响系统。
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from . import exitcodes, paths
from .storage import db, repo

log = logging.getLogger("bidwatch.watchdog")

STALL_GRACE = timedelta(hours=2, minutes=30)   # §9.2:距上个应完成槽位超 2.5h 视为停摆
BACKLOG_AFTER = timedelta(hours=24)
SITE_CONSEC_FAIL_LIMIT = 4                     # ≈2 天(每日两轮)
DISK_MIN_GB = 2.0
THROTTLE_HOURS = 24


def _expected_slot_deadline(now: datetime) -> tuple[datetime, datetime] | None:
    """(最近已过触发时刻的槽位触发时间, 该槽应完成的时刻=触发+宽限)。巡检时刻取自 config(RR-04)。"""
    from .schedule import schedule_runs
    slot_at = None
    for hm in schedule_runs():
        h, m = map(int, hm.split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= now:
            slot_at = max(slot_at, t) if slot_at else t
    return (slot_at, slot_at + STALL_GRACE) if slot_at else None


def run_watchdog(now: datetime | None = None, notify_fn=None) -> int:
    now = now or datetime.now()
    paths.ensure_runtime_dirs()
    if notify_fn is None:
        from .notify.desktop import notify as notify_fn
    alerts: list[str] = []
    code = exitcodes.OK

    def alert(kind: str, message: str, fatal: bool = False):
        nonlocal code
        code = exitcodes.worst(code, exitcodes.ALERT)
        alerts.append(f"{kind}: {message}")
        last = None
        try:
            conn = db.connect(paths.DB_PATH)
            last = repo.kv_get(conn, f"watchdog_alert_{kind}")
            conn.close()
        except Exception:
            pass
        if last == now.strftime("%Y-%m-%d"):
            log.info("[看门狗] %s(今日已提醒,节流)", message)
            return
        log.warning("[看门狗] %s", message)
        try:
            notify_fn("bidwatch 看门狗", message)
        except Exception:
            log.exception("桌面通知失败")
        try:
            conn = db.connect(paths.DB_PATH)
            db.init_schema(conn)
            repo.kv_set(conn, f"watchdog_alert_{kind}", now.strftime("%Y-%m-%d"))
            conn.close()
        except Exception:
            pass

    # 1) 停摆(RR-01 核心):槽位触发后没有更新的成功轮,且已过宽限 → 停摆
    if not paths.DB_PATH.exists():
        alert("停摆", "数据库不存在,巡检从未运行")
        log.info("[看门狗] 检查完成: %s", "; ".join(alerts) or "全部正常")
        return code
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    last_ok = repo.last_ok_run(conn)
    expected = _expected_slot_deadline(now)
    if expected:
        slot_at, due_at = expected
        if now >= due_at and (last_ok is None or datetime.fromisoformat(last_ok["started_at"]) < slot_at):
            when = last_ok["started_at"] if last_ok else "从未"
            alert("停摆", f"今日 {slot_at:%H:%M} 槽位无成功轮次(最近成功 {when}),巡检疑似停摆")
        else:
            log.info("[看门狗] 停摆检查正常(最近成功 %s)", last_ok["started_at"] if last_ok else "-")
    elif last_ok is None:
        pass   # 当日首个槽位前,不告警

    # 2) 待发积压(FR-29 联动)
    old_pending = conn.execute(
        "SELECT COUNT(*) FROM notices WHERE status='pending' AND first_seen < datetime('now', ?)",
        (f'-{int(BACKLOG_AFTER.total_seconds() // 3600)} hours',)).fetchone()[0]
    if old_pending:
        alert("积压", f"{old_pending} 条公告待发超过 24 小时(邮件链路疑似故障)")

    # 3) 邮件双失败
    last_mail = conn.execute(
        "SELECT mail_status, started_at FROM runs WHERE mail_status IS NOT NULL "
        "ORDER BY started_at DESC LIMIT 1").fetchone()
    if last_mail and last_mail["mail_status"] == "dual_fail":
        alert("邮件", "最近一轮邮件双通道失败(待发已落盘,修复后自动补发)")

    # 4) 站点连败(DATA-17)
    bad = conn.execute(
        "SELECT site, consec_fail, last_ok_at FROM site_health WHERE consec_fail >= ?",
        (SITE_CONSEC_FAIL_LIMIT,)).fetchall()
    for r in bad:
        alert("站点", f"站点 {r['site']} 连续失败 {r['consec_fail']} 次(最近成功 {r['last_ok_at'] or '从未'})")

    # 5) 环境:磁盘 / ego 可执行
    try:
        free_gb = shutil.disk_usage("C:").free / 1024 ** 3
        if free_gb < DISK_MIN_GB:
            alert("磁盘", f"C 盘余量 {free_gb:.1f} GB,低于 {DISK_MIN_GB} GB")
    except Exception:
        pass
    try:
        from .config import load_config
        cfg = load_config(paths.CONFIG_PATH)
        ego_exe = ((cfg.raw.get("nodes") or {}).get("ego") or {}).get("exe", "ego-browser")
        if ego_exe and ("/" in ego_exe or "\\" in ego_exe):
            if not Path(ego_exe).exists():
                alert("环境", f"ego-browser 路径不存在: {ego_exe}")
    except Exception:
        pass
    conn.close()

    log.info("[看门狗] 检查完成: %s", "; ".join(alerts) or "全部正常")
    return code
