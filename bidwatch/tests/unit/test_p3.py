"""P3 测试:看门狗五项检查与节流、迁移(v2.1/v1)、计划任务命令串。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import bidwatch.watchdog as wd
from bidwatch.schedule import build_ps, task_definitions
from bidwatch.storage import db, migrate, repo


@pytest.fixture()
def wenv(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths_module(), "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(paths_module(), "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(paths_module(), "LOCK_PATH", tmp_path / "lock")
    monkeypatch.setattr(paths_module(), "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(paths_module(), "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(paths_module(), "SPOOL_DIR", tmp_path / "spool")
    conn = db.connect(paths_module().DB_PATH)
    db.init_schema(conn)
    # 放一份当日备份:看门狗会检查备份是否新鲜可用(DATA-21)
    import shutil
    from datetime import date
    (tmp_path / "backup").mkdir(exist_ok=True)
    shutil.copy(tmp_path / "test.db", tmp_path / "backup" / f"bidwatch-{date.today()}.db")
    yield conn
    conn.close()


def paths_module():
    from bidwatch import paths
    return paths


def test_watchdog_stalled_after_grace(wenv, tmp_path: Path):
    now = datetime(2026, 12, 10, 11, 0)   # 08:30 槽已过 2.5h 宽限
    rid = repo.start_run(wenv, trigger="scheduled", slot="morning", version="t")
    repo.finish_run(wenv, rid, 0)
    # 最后一轮成功在昨天 20:00 → 今日 08:30 槽位无成功轮 → 停摆
    wenv.execute("UPDATE runs SET started_at='2026-12-09T20:00:00' WHERE run_id=?", (rid,))
    wenv.commit()
    sent = []
    code = wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert code == 2 and any("停摆" in s for s in sent)
    # 节流:同日二次不再发通知
    sent.clear()
    wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert sent == []


def test_watchdog_ok_when_fresh(wenv):
    now = datetime(2026, 12, 10, 9, 30)   # 首槽宽限期内
    rid = repo.start_run(wenv, trigger="scheduled", slot="morning", version="t")
    repo.finish_run(wenv, rid, 0)
    wenv.execute("UPDATE runs SET started_at=? WHERE run_id=?", (now.isoformat(), rid))
    wenv.commit()
    sent = []
    code = wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert code == 0 and sent == []


def test_watchdog_backlog_and_dual_fail(wenv):
    now = datetime(2026, 12, 10, 9, 30)
    rid = repo.start_run(wenv, trigger="scheduled", slot="morning", version="t")
    repo.finish_run(wenv, rid, 0, mail_status="dual_fail")
    wenv.execute("UPDATE runs SET started_at=? WHERE run_id=?", (now.isoformat(), rid))
    k = repo.save_notice(wenv, site="s", notice_type="招标公告", native_id="x",
                         title="t", url="http://x")
    wenv.execute("UPDATE notices SET first_seen='2026-12-08T08:00:00' WHERE dedup_key=?", (k,))
    wenv.commit()
    sent = []
    code = wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert code == 2
    assert any("待发超过 24 小时" in s for s in sent) and any("邮件双通道失败" in s for s in sent)


def test_watchdog_site_consec_fail(wenv):
    now = datetime(2026, 12, 10, 9, 30)
    rid = repo.start_run(wenv, trigger="scheduled", slot="morning", version="t")
    repo.finish_run(wenv, rid, 0)
    wenv.execute("UPDATE runs SET started_at=? WHERE run_id=?", (now.isoformat(), rid))
    for _ in range(4):
        repo.health_update(wenv, "chnenergy", ok=False, status="blocked")
    wenv.commit()
    sent = []
    code = wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert code == 2 and any("chnenergy" in s for s in sent)


def test_watchdog_alerts_when_backup_missing_or_stale(wenv, tmp_path: Path):
    from datetime import date

    from bidwatch.storage import backup as backup_mod
    now = datetime(2026, 12, 10, 9, 30)
    backup_file = tmp_path / "backup" / f"bidwatch-{date.today()}.db"
    backup_file.unlink()
    sent = []
    code = wd.run_watchdog(now=now, notify_fn=lambda t, b: sent.append(b))
    assert code == 2 and any("备份不存在" in s for s in sent)
    # 放一份 6 天前的旧备份(相对 12-11):仍然告警
    (tmp_path / "backup" / "bidwatch-2026-12-05.db").write_bytes(
        (tmp_path / "test.db").read_bytes())
    sent.clear()
    wd.run_watchdog(now=datetime(2026, 12, 11, 9, 30), notify_fn=lambda t, b: sent.append(b))
    assert any("6 天前" in s for s in sent)


def test_registry_isolates_broken_adapter_module(monkeypatch):
    """一个适配器模块改坏,只让该站不可用,其余照常;失败原因能被 get_adapter 报出来。"""
    from bidwatch.sites import registry
    monkeypatch.setattr(registry, "_MODULES", registry._MODULES + ("broken_module_xyz",))
    registry.auto_discover()
    errors = registry.import_errors()
    assert set(errors) == {"broken_module_xyz"}
    assert "sgcc" in registry.list_adapters() and "chdtp" in registry.list_adapters()
    with pytest.raises(registry.SiteNotImplemented, match="导入失败"):
        registry.get_adapter("broken_module_xyz")
    # 修好后(模块清单恢复)下一轮即恢复
    monkeypatch.setattr(registry, "_MODULES", registry._MODULES[:-1])
    registry.auto_discover()
    assert registry.import_errors() == {}


def test_migrate_legacy_db(tmp_path: Path, wenv):
    legacy = tmp_path / "old.db"
    src = sqlite3.connect(legacy)
    src.execute("CREATE TABLE notices (dedupe_key, site, site_name, title, notice_type, url, "
                "pub_date, deadline, is_changed, notified_at, created_at)")
    rows = [
        ("chnenergy_招标公告_h1", "chnenergy", "国能E招", "AVC 公告甲", "招标公告", "http://x/1",
         "2026-10-28", "", 0, None, "2026-10-29 11:50:24"),
        ("chdtp_货物_h2", "chdtp", "华电集团电商", "AVC 控制平台项目招标公告", "货物", "http://x/2",
         "2026-09-24", "", 0, None, "2026-10-29 16:15:45"),
        ("cweme_招标公告_h3", "cweme", "大唐(犀维)", "已发过的公告", "招标公告", "http://x/3",
         "2026-10-20", "", 0, "2026-10-21 08:00:00", "2026-10-20 12:00:00"),
    ]
    src.executemany("INSERT INTO notices VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    src.commit()
    src.close()
    stats = migrate.migrate_legacy_db(legacy, wenv, dry_run=True)
    assert stats == {"pending": 2, "skipped_notified": 1, "skipped_dup": 0}
    stats = migrate.migrate_legacy_db(legacy, wenv, dry_run=False)
    assert stats["pending"] == 2
    keys = {r["dedup_key"] for r in wenv.execute("SELECT dedup_key FROM notices").fetchall()}
    assert "chnenergy|招标公告|h1" in keys
    assert "chdtp|非招标公告|h2" in keys     # DATA-07:货物 → 非招标公告
    # 幂等:重跑全跳过
    stats2 = migrate.migrate_legacy_db(legacy, wenv)
    assert stats2["pending"] == 0 and stats2["skipped_dup"] == 2


def test_migrate_v1_seen(tmp_path: Path, wenv):
    seen = tmp_path / "seen.json"
    seen.write_text(json.dumps({
        "a": {"first_seen": "2026-10-23T10:35:33", "title": "四川华电木里河 AVC 控制平台项目招标公告",
              "site": "中国华电集团电子商务平台", "date": "2026-09-24"},
        "b": {"first_seen": "2026-10-23T10:35:33", "title": "国能某 AVC 公告",
              "site": "国能E招", "date": "2026-08-20"},
    }, ensure_ascii=False), encoding="utf-8")
    stats = migrate.migrate_v1_seen(seen, wenv)
    assert stats["notified"] == 2
    rows = wenv.execute("SELECT site, status FROM notices ORDER BY site").fetchall()
    assert {("chdtp", "notified"), ("chnenergy", "notified")} <= {(r[0], r[1]) for r in rows}


def test_schedule_definitions_and_ps():
    defs = task_definitions()
    assert [t["name"] for t in defs] == ["ebid-round-0830", "ebid-round-1430", "ebid-watchdog"]
    ps_daily = build_ps(defs[0])
    assert "-Daily -At '08:30'" in ps_daily and "StartWhenAvailable" in ps_daily
    assert "run --slot morning" in ps_daily
    ps_hourly = build_ps(defs[2])
    # 看门狗=24 个每日触发器:按间隔重复在本机不可靠(重复时长写不进去,任务只运行一次)
    from bidwatch.schedule import WATCHDOG_MINUTE, WATCHDOG_TRIGGER_COUNT
    assert ps_hourly.count("-Daily -At '") == WATCHDOG_TRIGGER_COUNT == 24 and "watchdog" in ps_hourly
    assert f"-Daily -At '00:{WATCHDOG_MINUTE:02d}'" in ps_hourly
    assert "Repetition" not in ps_hourly
    assert "$ErrorActionPreference = 'Stop'" in ps_daily and "-AllowStartIfOnBatteries" in ps_daily


def test_schedule_definitions_follow_config_runs():
    """RR-04:任务时间与槽位名跟随 config.schedule.runs,而不是写死。"""
    from bidwatch.schedule import schedule_runs, slot_names, task_definitions
    defs = task_definitions(["09:00", "15:00", "21:00"])
    assert [d["name"] for d in defs] == ["ebid-round-0900", "ebid-round-1500", "ebid-round-2100",
                                         "ebid-watchdog"]
    assert [d["args"] for d in defs[:3]] == ["run --slot morning", "run --slot afternoon", "run --slot s3"]
    assert slot_names(["09:00", "15:00", "21:00"]) == ["morning", "afternoon", "s3"]
    assert "-Daily -At '21:00'" in build_ps(defs[2])
    assert schedule_runs() == ["08:30", "14:30"]   # 仓库当前配置


def test_watchdog_writes_heartbeat(wenv):
    """看门狗每次运行都写心跳:巡检轮次与 doctor 靠它反过来监视看门狗。"""
    now = datetime(2026, 12, 11, 9, 30)
    wd.run_watchdog(now=now, notify_fn=lambda t, b: None)
    assert repo.kv_get(wenv, "watchdog_last_run") == now.isoformat(timespec="seconds")


def test_watchdog_heartbeat_helpers(wenv):
    import bidwatch.watchdog as w
    now = datetime(2026, 12, 11, 12, 0)
    assert w.heartbeat_age(now) is None and w.heartbeat_text(now) == "从未运行"
    assert not w.heartbeat_is_fresh(now)
    w.record_heartbeat(now - timedelta(hours=5))
    assert not w.heartbeat_is_fresh(now) and w.heartbeat_text(now) == "5.0 小时前"
    w.record_heartbeat(now - timedelta(minutes=20))
    assert w.heartbeat_is_fresh(now) and w.heartbeat_text(now) == "20 分钟前"


def test_watchdog_missing_db(tmp_path: Path, monkeypatch):
    from bidwatch import paths
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "nope.db")
    sent = []
    code = wd.run_watchdog(now=datetime(2026, 12, 10, 10, 0),
                           notify_fn=lambda t, b: sent.append(b))
    assert code == 2 and sent
