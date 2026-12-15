"""运行状态一览(OPS-03、RR-07):不进容器、不翻日志,一条命令看「今天跑没跑、各站多少条、邮件发没发」。只读。"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from . import paths


def build_status(conn: sqlite3.Connection, recent_rounds: int = 5) -> list[str]:
    from .config import load_config
    from .schedule import verify_tasks
    from .watchdog import heartbeat_is_fresh, heartbeat_text

    try:
        sites = load_config(paths.CONFIG_PATH).sites
    except Exception:
        sites = {}
    now = datetime.now()
    conn.row_factory = sqlite3.Row
    lines: list[str] = []

    lines.append(f"最近 {recent_rounds} 轮:")
    for r in conn.execute("SELECT trigger, slot, exit_code, mail_status, started_at, finished_at FROM runs "
                          "ORDER BY started_at DESC LIMIT ?", (recent_rounds,)):
        if r["finished_at"] and r["started_at"]:
            try:
                minutes = int((datetime.fromisoformat(r["finished_at"])
                               - datetime.fromisoformat(r["started_at"])).total_seconds() // 60)
                spent = f",用时 {minutes} 分"
            except ValueError:
                spent = ""
        else:
            spent = ""
        state = r["exit_code"] if r["exit_code"] is not None else "运行中"
        lines.append(f"  {r['started_at'][5:16].replace('T', ' ')} | {r['trigger']:<9} | "
                     f"槽位 {r['slot'] or '-':<9} | 退出码 {state} | 邮件 {r['mail_status'] or '-'}{spent}")
    today = now.strftime("%Y-%m-%d")
    done = [r["slot"] for r in conn.execute("SELECT slot FROM slots WHERE day=?", (today,))]
    lines.append(f"今日({today})已完成的槽位: {', '.join(done) or '无'}")

    lines.append("各站最近一轮:")
    for h in conn.execute("SELECT * FROM site_health ORDER BY site").fetchall():
        sc = sites.get(h["site"])
        label = (sc.name if sc else h["site"]) + ("(灰度)" if sc is not None and sc.gray else "")
        s = conn.execute(
            "SELECT s.status, s.scanned, s.matched, s.new, s.error, r.started_at, s.stop_reason "
            "FROM site_runs s JOIN runs r ON r.run_id = s.run_id WHERE s.site=? ORDER BY s.rowid DESC LIMIT 1",
            (h["site"],)).fetchone()
        if s is None:
            lines.append(f"  {label}: 还没有采集记录")
            continue
        fail = f",连续失败 {h['consec_fail']} 轮" if h["consec_fail"] else ""
        err = f"  ⚠ {str(s['error'])[:70]}" if s["error"] else ""
        lines.append(f"  {label}: {s['status']},扫描 {s['scanned']},命中 {s['matched']},新增 {s['new']},"
                     f"采集于 {s['started_at'][5:16].replace('T', ' ')}{fail}{err}")
        if s["stop_reason"]:
            lines.append(f"      停止原因: {s['stop_reason'][:150]}")

    counts = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) n FROM notices GROUP BY status")}
    oldest = conn.execute("SELECT first_seen FROM notices WHERE status='pending' "
                          "ORDER BY first_seen LIMIT 1").fetchone()
    lines.append(f"库内公告: 已通知 {counts.get('notified', 0)} | 待发 {counts.get('pending', 0)} | "
                 f"灰度 {counts.get('gray', 0)} | 基线 {counts.get('baselined', 0)}"
                 + (f"  ⚠ 最旧一条待发见于 {oldest[0]}" if oldest else ""))

    fresh = heartbeat_is_fresh()
    lines.append(f"看门狗: {heartbeat_text()}运行过" + ("" if fresh else "  ⚠ 已超过 3 小时没有运行"))
    try:
        _, results = verify_tasks()
        for passed, message in results:
            lines.append(("  " if passed else "  ⚠ ") + message)
    except Exception as e:
        lines.append(f"  ⚠ 计划任务检查失败: {e}")
    return lines


def print_status() -> int:
    from . import exitcodes
    from .history import DatabaseMissing, _ro_conn

    paths.ensure_runtime_dirs()
    try:
        conn = _ro_conn()
    except DatabaseMissing as e:
        print(e)
        return exitcodes.ALERT
    try:
        for line in build_status(conn):
            print(line)
    finally:
        conn.close()
    return 0
