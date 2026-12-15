"""六表 DAO。P0 覆盖引擎/看门狗所需的最小集合,P1~P3 在此扩充,签名保持稳定。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta

from .. import clock


def now() -> str:
    return clock.now().isoformat(timespec="seconds")


def make_dedup_key(site: str, notice_type: str, native_id: str | None,
                   title: str = "", pub_date: str = "") -> str:
    """DATA-04:站点+类型+站点内 ID;无 ID 用 sha256(规范标题+发布日期)。"""
    if native_id:
        return f"{site}|{notice_type}|{native_id}"
    normalized = "".join(str(title).split()) + "|" + str(pub_date or "")
    return f"{site}|{notice_type}|sha256:{hashlib.sha256(normalized.encode()).hexdigest()[:16]}"


# ---------- notices ----------

def notice_exists(conn: sqlite3.Connection, dedup_key: str) -> bool:
    return conn.execute("SELECT 1 FROM notices WHERE dedup_key=?", (dedup_key,)).fetchone() is not None


def save_notice(conn: sqlite3.Connection, *, site: str, notice_type: str, native_id: str | None,
                title: str, url: str, pub_date: str | None = None, deadline: str | None = None,
                purchaser: str | None = None, search_hit: bool = False,
                matched_by: str | None = None, status: str = "pending", content: str | None = None,
                project_no: str | None = None, channel: str | None = None) -> str:
    key = make_dedup_key(site, notice_type, native_id, title, pub_date or "")
    conn.execute(
        """INSERT OR IGNORE INTO notices
           (dedup_key, site, notice_type, native_id, title, url, pub_date, deadline,
            purchaser, search_hit, matched_by, status, content, project_no, channel)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key, site, notice_type, native_id, title, url, pub_date, deadline,
         purchaser, int(search_hit), matched_by, status, content, project_no, channel),
    )
    conn.commit()
    return key


def notice_deadline(conn: sqlite3.Connection, dedup_key: str) -> str | None:
    row = conn.execute("SELECT deadline FROM notices WHERE dedup_key=?", (dedup_key,)).fetchone()
    return row[0] if row else None


def requeue_for_deadline_change(conn: sqlite3.Connection, dedup_key: str, new_deadline: str) -> None:
    """DATA-11:已通知公告截止时间变化 → 回到 pending 并标注。

    同时清掉该公告的送达台账:台账记录的是「旧截止时间那一版」已送达,不清掉的话
    重发时各渠道都会把它当成已送达而跳过,结果标成已通知却没发出去。
    """
    conn.execute(
        "UPDATE notices SET status='pending', deadline=?, deadline_flag=1, notified_at=NULL WHERE dedup_key=?",
        (new_deadline, dedup_key),
    )
    conn.execute("DELETE FROM deliveries WHERE dedup_key=?", (dedup_key,))
    conn.commit()


def notice_status(conn: sqlite3.Connection, dedup_key: str) -> str | None:
    row = conn.execute("SELECT status FROM notices WHERE dedup_key=?", (dedup_key,)).fetchone()
    return row[0] if row else None


def update_deadline(conn: sqlite3.Connection, dedup_key: str, deadline: str) -> None:
    conn.execute("UPDATE notices SET deadline=? WHERE dedup_key=?", (deadline, dedup_key))
    conn.commit()


def get_pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM notices WHERE status='pending' ORDER BY first_seen").fetchall()


def mark_notified(conn: sqlite3.Connection, dedup_keys: list[str]) -> None:
    conn.executemany(
        "UPDATE notices SET status='notified', notified_at=? WHERE dedup_key=?",
        [(now(), k) for k in dedup_keys],
    )
    conn.commit()


def count_all(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0]


# ---------- deliveries(DATA-24) ----------

def _recipient_hash(recipient: str) -> str:
    return hashlib.sha256(recipient.strip().encode()).hexdigest()


def delivered_keys(conn: sqlite3.Connection, channel: str, recipient: str) -> set[str]:
    rows = conn.execute(
        """SELECT d.dedup_key FROM deliveries d JOIN notices n ON n.dedup_key = d.dedup_key
           WHERE d.channel=? AND d.recipient_hash=? AND d.success=1 AND n.status='pending'""",
        (channel, _recipient_hash(recipient)),
    ).fetchall()
    return {r[0] for r in rows}


def record_delivery(conn: sqlite3.Connection, dedup_keys: list[str], channel: str,
                    recipient: str, success: bool) -> None:
    rh = _recipient_hash(recipient)
    conn.executemany(
        """INSERT INTO deliveries (dedup_key, channel, recipient_hash, success, attempts, updated_at)
           VALUES (?,?,?,?,1,?)
           ON CONFLICT(dedup_key, channel, recipient_hash) DO UPDATE SET
             success = MAX(deliveries.success, excluded.success),
             attempts = deliveries.attempts + 1,
             updated_at = excluded.updated_at""",
        [(k, channel, rh, int(success), now()) for k in dedup_keys],
    )
    conn.commit()


# ---------- runs(FR-39) ----------

def start_run(conn: sqlite3.Connection, trigger: str, slot: str | None, version: str) -> str:
    run_id = clock.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    conn.execute(
        "INSERT INTO runs (run_id, trigger, slot, started_at, version) VALUES (?,?,?,?,?)",
        (run_id, trigger, slot, now(), version),
    )
    conn.commit()
    return run_id


def finish_run(conn: sqlite3.Connection, run_id: str, exit_code: int, new_hits: int = 0,
               mail_status: str | None = None, sites_summary: dict | None = None) -> None:
    conn.execute(
        "UPDATE runs SET finished_at=?, exit_code=?, new_hits=?, mail_status=?, sites_json=? WHERE run_id=?",
        (now(), exit_code, new_hits, mail_status,
         json.dumps(sites_summary, ensure_ascii=False) if sites_summary else None, run_id),
    )
    conn.commit()


ABANDONED_RUN_NOTE = "进程中断:轮次没有正常结束(机器睡眠/关机,或超过任务计划的运行时限被终止)"


def close_abandoned_runs(conn: sqlite3.Connection, exit_code: int) -> list[str]:
    """把没有结束时间的旧轮次标成失败。只能在持有轮次锁时调用:此时不可能有别的轮次在跑,
    没结束的记录一定是被中断的进程留下的(否则它会永远显示「运行中」)。"""
    stale = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE finished_at IS NULL")]
    if stale:
        conn.executemany(
            "UPDATE runs SET finished_at=?, exit_code=?, sites_json=? WHERE run_id=? AND finished_at IS NULL",
            [(now(), exit_code, json.dumps({"error": ABANDONED_RUN_NOTE}, ensure_ascii=False), rid)
             for rid in stale])
        conn.commit()
    return stale


def last_ok_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM runs WHERE exit_code=0 ORDER BY started_at DESC LIMIT 1"
    ).fetchone()


# ---------- slots(FR-02/DATA-15) ----------

def slot_done(conn: sqlite3.Connection, day: str, slot: str) -> bool:
    return conn.execute("SELECT 1 FROM slots WHERE day=? AND slot=?", (day, slot)).fetchone() is not None


def mark_slot_done(conn: sqlite3.Connection, day: str, slot: str, run_id: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO slots (day, slot, done_at, run_id) VALUES (?,?,?,?)",
        (day, slot, now(), run_id),
    )
    conn.commit()


# ---------- negcache(FR-21/22) ----------

def negcache_add(conn: sqlite3.Connection, site: str, native_id: str, reason: str,
               vocab_hash: str | None = None) -> None:
    """记「正文已取且未命中」。vocab_hash 是判定时所用核心词库的指纹:词库变了,旧记录自动失效。"""
    conn.execute(
        "INSERT OR REPLACE INTO negcache (site, native_id, tried_at, reason, vocab_hash) VALUES (?,?,?,?,?)",
        (site, native_id, now(), reason, vocab_hash),
    )
    conn.commit()


def negcache_has(conn: sqlite3.Connection, site: str, native_id: str,
                vocab_hash: str | None = None) -> bool:
    """是否已判定过「未命中」。带了词库指纹时,只有指纹相同才算数——
    用户加了新词之后,以前判为未命中的公告要重新取正文再判一次。"""
    row = conn.execute(
        "SELECT vocab_hash FROM negcache WHERE site=? AND native_id=?", (site, native_id)
    ).fetchone()
    if row is None:
        return False
    return row[0] == vocab_hash if vocab_hash is not None else True


def negcache_prune(conn: sqlite3.Connection, keep_days: int = 120) -> int:
    """负缓存保留期:到期后重新取正文再判,兜住词库之外的判断条件变化。"""
    cutoff = (clock.now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    cur = conn.execute("DELETE FROM negcache WHERE tried_at < ?", (cutoff,))
    conn.commit()
    return cur.rowcount


# ---------- site_health(DATA-17) ----------

def health_get(conn: sqlite3.Connection, site: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM site_health WHERE site=?", (site,)).fetchone()


def health_update(conn: sqlite3.Connection, site: str, *, ok: bool, status: str | None = None,
                advance: bool = True) -> None:
    """更新站点健康状态。ok 时连续失败清零;advance=False(partial)时不动最近成功时间,
    这样下一轮的采集窗口仍从旧水位起算,没翻到的那段不会被跳过。"""
    cur = health_get(conn, site)
    if ok:
        consec = 0
        last_ok = now() if advance else (cur["last_ok_at"] if cur else None)
    else:
        consec = (cur["consec_fail"] if cur else 0) + 1
        last_ok = cur["last_ok_at"] if cur else None
    if cur:
        conn.execute(
            "UPDATE site_health SET consec_fail=?, last_ok_at=? WHERE site=?",
            (consec, last_ok, site),
        )
    else:
        conn.execute(
            "INSERT INTO site_health (site, consec_fail, last_ok_at) VALUES (?,?,?)",
            (site, consec, last_ok),
        )
    conn.commit()


def health_mark_alerted(conn: sqlite3.Connection, site: str) -> None:
    """记下告警已发出(last_alert_at 用于 24 小时节流;last_alert_kind='alerting' 表示告警未恢复)。"""
    conn.execute("UPDATE site_health SET last_alert_at=?, last_alert_kind='alerting' WHERE site=?",
                 (now(), site))
    conn.commit()


def health_clear_alert(conn: sqlite3.Connection, site: str) -> None:
    conn.execute("UPDATE site_health SET last_alert_kind=NULL WHERE site=?", (site,))
    conn.commit()


def latest_site_run(conn: sqlite3.Connection, site: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM site_runs WHERE site=? ORDER BY rowid DESC LIMIT 1", (site,)).fetchone()


# ---------- scan_seen(FR-42 增量停止:已扫描指纹,按日滚动) ----------

def _fp(site: str, title: str, url: str) -> str:
    import hashlib
    return hashlib.sha256((site + "|" + str(title) + "|" + str(url)).encode()).hexdigest()[:16]


def scan_seen_new_count(conn: sqlite3.Connection, site: str, items: list) -> int:
    """items: [(title, url)];返回本轮未见过的条数(FR-42)。"""
    if not items:
        return 0
    pairs = [(_fp(site, t, u), t, u) for t, u in items]
    marks = ",".join("?" for _ in pairs)
    known = {r[0] for r in conn.execute(
        f"SELECT fp FROM scan_seen WHERE site=? AND fp IN ({marks})", (site, *[p[0] for p in pairs]))}
    return sum(1 for p in pairs if p[0] not in known)


def scan_seen_add(conn: sqlite3.Connection, site: str, items: list) -> None:
    pairs = [(_fp(site, t, u), t, u) for t, u in items]
    today = clock.now().strftime("%Y-%m-%d")
    conn.executemany(
        "INSERT OR REPLACE INTO scan_seen (site, fp, day) VALUES (?,?,?)",
        [(site, p[0], today) for p in pairs])   # 列序:site=站名, fp=指纹(此前颠倒致增量停止失效)
    conn.commit()


def scan_seen_prune(conn: sqlite3.Connection, keep_days: int = 8) -> None:
    conn.execute("DELETE FROM scan_seen WHERE day < date('now', ?)", (f'-{keep_days} days',))
    conn.commit()


# ---------- kv ----------

def kv_get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))
    conn.commit()


# ---------- 最近扫描到的标题(含未命中;供词库预演,OPS-11) ----------

def seen_titles_record(conn: sqlite3.Connection, site: str, rows: list) -> None:
    """rows: [(title, native_id, url, pub_date, channel)];按「站点 + 站内标识」去重,重复出现只刷新 last_seen。"""
    if not rows:
        return
    ts = now()
    conn.executemany(
        """INSERT INTO scanned_titles (site, native_id, url, title, pub_date, channel, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(site, native_id) DO UPDATE SET url=excluded.url, title=excluded.title,
             pub_date=excluded.pub_date, channel=excluded.channel, last_seen=excluded.last_seen""",
        [(site, r[1], r[2], r[0], r[3], r[4], ts, ts) for r in rows],
    )
    conn.commit()


def seen_titles_recent(conn: sqlite3.Connection, days: int = 7) -> list[sqlite3.Row]:
    cutoff = (clock.now() - timedelta(days=days)).isoformat(timespec="seconds")
    return conn.execute("SELECT site, native_id, url, title, pub_date FROM scanned_titles "
                       "WHERE last_seen >= ? ORDER BY last_seen DESC", (cutoff,)).fetchall()


def seen_titles_prune(conn: sqlite3.Connection, keep_days: int = 8) -> int:
    cutoff = (clock.now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    cur = conn.execute("DELETE FROM scanned_titles WHERE last_seen < ?", (cutoff,))
    conn.commit()
    return cur.rowcount


# ---------- 轮次明细保留期(DATA-23) ----------

def prune_runs(conn: sqlite3.Connection, keep_days: int = 400) -> int:
    """轮次明细只保留 keep_days 天;公告与送达台账不删。返回删除的轮次数。"""
    cutoff = (clock.now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    old = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE started_at < ?", (cutoff,))]
    if not old:
        return 0
    marks = ",".join("?" for _ in old)
    conn.execute(f"DELETE FROM site_runs WHERE run_id IN ({marks})", old)
    conn.execute(f"DELETE FROM runs WHERE run_id IN ({marks})", old)
    conn.commit()
    return len(old)
