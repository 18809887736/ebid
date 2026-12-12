"""P0 存储层测试:schema、notices 去重、deliveries 台账、slots、negcache、备份。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from bidwatch.storage import backup, db, repo


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "test.db")
    db.init_schema(c)
    yield c
    c.close()


def test_schema_six_tables(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"notices", "deliveries", "runs", "site_runs", "slots", "negcache",
            "site_health", "kv"} <= names


def test_notice_dedup_native_id(conn):
    k = repo.save_notice(conn, site="chnenergy", notice_type="招标公告", native_id="abc",
                         title="某 AVC 招标公告", url="http://x/1.html", deadline="2026-12-31",
                         matched_by="AVC|标题")
    assert k == "chnenergy|招标公告|abc"
    assert repo.notice_exists(conn, k)
    # 同键再存:不产生新行
    repo.save_notice(conn, site="chnenergy", notice_type="招标公告", native_id="abc",
                     title="某 AVC 招标公告", url="http://x/1.html")
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 1


def test_notice_dedup_fallback_hash_when_no_native_id(conn):
    a = repo.make_dedup_key("cweme", "招标公告", None, "  某 AVC 公告 ", "2026-12-10")
    b = repo.make_dedup_key("cweme", "招标公告", None, "某AVC公告", "2026-12-10")
    assert a == b  # 规范标题(去空白)相同 → 同键


def test_deadline_change_requeue(conn):
    k = repo.save_notice(conn, site="cweme", notice_type="招标公告", native_id="d1",
                         title="AVC 公告", url="http://x/2.html", deadline="2026-12-20")
    repo.mark_notified(conn, [k])
    assert conn.execute("SELECT status FROM notices WHERE dedup_key=?", (k,)).fetchone()[0] == "notified"
    repo.requeue_for_deadline_change(conn, k, "2026-12-25")
    row = conn.execute("SELECT status, deadline, deadline_flag FROM notices WHERE dedup_key=?", (k,)).fetchone()
    assert row[0] == "pending" and row[1] == "2026-12-25" and row[2] == 1
    assert len(repo.get_pending(conn)) == 1


def test_deliveries_ledger_per_channel(conn):
    k = repo.save_notice(conn, site="cweme", notice_type="招标公告", native_id="m1",
                         title="AVC 公告二", url="http://x/3.html")
    repo.record_delivery(conn, [k], "smtp_primary", "me@example.com", success=True)
    repo.record_delivery(conn, [k], "smtp_secondary", "me@example.com", success=False)
    assert repo.delivered_keys(conn, "smtp_primary", "me@example.com") == {k}
    assert repo.delivered_keys(conn, "smtp_secondary", "me@example.com") == set()
    # 重试成功后:两渠道都绿;attempts 累加
    repo.record_delivery(conn, [k], "smtp_secondary", "me@example.com", success=True)
    row = conn.execute("SELECT success, attempts FROM deliveries WHERE channel='smtp_secondary'").fetchone()
    assert row[0] == 1 and row[1] == 2


def test_slots_and_runs(conn):
    rid = repo.start_run(conn, trigger="scheduled", slot="morning", version="0.1.0")
    assert not repo.slot_done(conn, "2026-12-10", "morning")
    repo.finish_run(conn, rid, exit_code=0, new_hits=3, mail_status="sent")
    repo.mark_slot_done(conn, "2026-12-10", "morning", rid)
    assert repo.slot_done(conn, "2026-12-10", "morning")
    last = repo.last_ok_run(conn)
    assert last["run_id"] == rid and last["exit_code"] == 0


def test_negcache_and_health(conn):
    repo.negcache_add(conn, "sgcc", "n1", "正文已取未命中")
    assert repo.negcache_has(conn, "sgcc", "n1")
    repo.health_update(conn, "sgcc", ok=False, status="blocked")
    repo.health_update(conn, "sgcc", ok=False, status="blocked")
    assert repo.health_get(conn, "sgcc")["consec_fail"] == 2
    repo.health_update(conn, "sgcc", ok=True)
    assert repo.health_get(conn, "sgcc")["consec_fail"] == 0


def test_backup_daily_and_prune(conn, tmp_path: Path):
    bdir = tmp_path / "backup"
    p1 = backup.backup_daily(conn, tmp_path / "test.db", bdir, keep=2)
    assert p1 is not None and p1.exists()
    assert backup.backup_daily(conn, tmp_path / "test.db", bdir) is None  # 当日第二查跳过
    # 造旧文件验证 prune
    old = bdir / "bidwatch-2020-01-01.db"
    old.write_bytes(b"x")
    for i in range(3):
        (bdir / f"bidwatch-2026-12-0{i + 1}.db").write_bytes(b"x")
    backup._prune(bdir, keep=2)
    names = sorted(p.name for p in bdir.iterdir())
    assert len(names) == 2 and "bidwatch-2020-01-01.db" not in names


def test_scan_seen_supports_incremental_stop(conn):
    """FR-42:已扫描指纹——同页再见计 0 新增,新条目计 1,站点间隔离(列序 site/fp 曾颠倒,此测试守住)。"""
    items = [("标题A", "http://x/1"), ("标题B", "http://x/2")]
    assert repo.scan_seen_new_count(conn, "chnenergy", items) == 2
    repo.scan_seen_add(conn, "chnenergy", items)
    assert repo.scan_seen_new_count(conn, "chnenergy", items) == 0
    assert repo.scan_seen_new_count(conn, "chnenergy", items + [("标题C", "http://x/3")]) == 1
    assert repo.scan_seen_new_count(conn, "cweme", items) == 2
    assert conn.execute("SELECT site FROM scan_seen").fetchone()[0] == "chnenergy"
    # 按日滚动:今天的保留,超过保留期的清理
    conn.execute("INSERT INTO scan_seen (site, fp, day) VALUES ('chnenergy', 'old', '2000-01-01')")
    conn.commit()
    repo.scan_seen_prune(conn, keep_days=8)
    days = {r[0] for r in conn.execute("SELECT DISTINCT day FROM scan_seen")}
    assert "2000-01-01" not in days and len(days) == 1


def test_backup_verify_and_corrupt(conn, tmp_path: Path):
    """DATA-21:备份写出后要验证能打开、完整性 ok、公告数一致;坏文件必须被识别出来。"""
    from bidwatch.storage.backup import BackupError, backup_age_days, latest_backup, verify_backup

    bdir = tmp_path / "backup"
    conn.execute("INSERT INTO kv (key, value) VALUES ('k', 'v')")
    conn.commit()
    target = backup.backup_daily(conn, tmp_path / "test.db", bdir)
    counts = verify_backup(target)
    assert counts["notices"] == 0 and counts["kv"] == 1
    # 旧版本备份(缺后来新增的表)不算损坏
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("CREATE TABLE notices (x INTEGER)")
    old.execute("CREATE TABLE kv (key TEXT, value TEXT)")
    old.commit()
    old.close()
    assert verify_backup(tmp_path / "old.db")["scan_seen"] is None
    assert latest_backup(bdir) == target and backup_age_days(bdir) == 0
    assert repo.kv_get(conn, "last_backup_error") == ""
    # 损坏的备份:完整性检查必须失败,而不是静默通过
    bad = bdir / "bidwatch-2000-01-01.db"
    bad.write_bytes(b"this is not a sqlite file" * 50)
    with pytest.raises(BackupError):
        verify_backup(bad)
    with pytest.raises(BackupError):
        verify_backup(bdir / "missing.db")


def test_requeue_clears_delivery_ledger(conn):
    """重新通知时必须清掉旧的送达记录,否则重发会被各渠道当成已送达而跳过。"""
    k = repo.save_notice(conn, site="cweme", notice_type="招标公告", native_id="r1",
                         title="AVC 公告", url="http://x/r1", deadline="2026-12-20")
    repo.record_delivery(conn, [k], "smtp_primary", "me@example.com", success=True)
    assert repo.delivered_keys(conn, "smtp_primary", "me@example.com") == {k}   # 台账生效
    repo.mark_notified(conn, [k])
    repo.requeue_for_deadline_change(conn, k, "2026-12-26")
    assert repo.delivered_keys(conn, "smtp_primary", "me@example.com") == set()  # 重排后不会被当成已送达


def test_prune_runs_keeps_notices_and_recent_runs(conn):
    """DATA-23:轮次明细按保留期清理;公告与送达台账不删。"""
    old_id = repo.start_run(conn, trigger="manual", slot=None, version="t")
    conn.execute("UPDATE runs SET started_at='2020-01-01T00:00:00' WHERE run_id=?", (old_id,))
    conn.execute("INSERT INTO site_runs (run_id, site, ok) VALUES (?, 'fake', 1)", (old_id,))
    new_id = repo.start_run(conn, trigger="manual", slot=None, version="t")
    key = repo.save_notice(conn, site="fake", notice_type="招标公告", native_id="k",
                          title="AVC 公告", url="http://fake/k")
    repo.record_delivery(conn, [key], "smtp_primary", "me@example.com", success=True)
    conn.commit()

    assert repo.prune_runs(conn, keep_days=400) == 1
    remaining = {r[0] for r in conn.execute("SELECT run_id FROM runs")}
    assert remaining == {new_id}
    assert conn.execute("SELECT COUNT(*) FROM site_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 1
    assert repo.prune_runs(conn, keep_days=400) == 0   # 幂等


def test_project_no_is_stored_and_shown(conn):
    """DATA-02 扩展字段:项目编号入库并在汇总邮件里显示;旧的查询结果没有这一列时不报错。"""
    from bidwatch.notify.digest import build_digest
    key = repo.save_notice(conn, site="cweme", notice_type="招标公告", native_id="p1",
                           title="AVC 公告", url="https://www.cweme.cn/x", pub_date="2026-12-10",
                           purchaser="某电厂", project_no="CWEME-202612-001", matched_by="avc|标题")
    row = conn.execute("SELECT * FROM notices WHERE dedup_key=?", (key,)).fetchone()
    assert row["project_no"] == "CWEME-202612-001" and row["purchaser"] == "某电厂"
    html_part, _ = build_digest([row], {"cweme": "犀维"})
    assert "编号: CWEME-202612-001" in html_part and "某电厂" in html_part
    # 没有编号的行不显示「编号」;没有这一列的旧式行对象也不报错
    conn.execute("UPDATE notices SET project_no=NULL")
    conn.commit()
    row = conn.execute("SELECT * FROM notices WHERE dedup_key=?", (key,)).fetchone()
    assert "编号:" not in build_digest([row])[0]


def test_seen_titles_keeps_unmatched_and_rolls(conn):
    """OPS-11 的素材:最近扫描到的全部标题(含未命中)按站点+链接去重,按日滚动。"""
    repo.seen_titles_record(conn, "cweme", [("AVC 公告", "n1", "https://x/1", "2026-12-10", "列表接口"),
                                         ("不相关公告", "n2", "https://x/2", "2026-12-10", "列表接口")])
    repo.seen_titles_record(conn, "cweme", [("不相关公告", "n2", "https://x/2", "2026-12-10", "列表接口")])   # 重复只刷新
    # 门户类站点:链接都是同一个入口页,按站内标识区分
    repo.seen_titles_record(conn, "cdt_portal", [("AGC 公告甲", "1877107", "https://p/list", "2026-12-10", "站内搜索"),
                                               ("AGC 公告乙", "1877108", "https://p/list", "2026-12-10", "站内搜索")])
    rows = repo.seen_titles_recent(conn, days=7)
    assert len(rows) == 4 and {r["title"] for r in rows} == {"AVC 公告", "不相关公告", "AGC 公告甲", "AGC 公告乙"}
    assert repo.seen_titles_record(conn, "cweme", []) is None
    assert repo.seen_titles_prune(conn, keep_days=8) == 0
    conn.execute("UPDATE scanned_titles SET last_seen='2020-01-01T00:00:00'")
    conn.commit()
    assert repo.seen_titles_prune(conn, keep_days=8) == 4
