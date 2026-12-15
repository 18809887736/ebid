"""2026-12-13/14 生产实测的三个问题的回归测试:

1. 机器睡过了昨天 14:30 的槽位,次日 08:34 醒来由任务计划补跑——这一轮属于昨天,不能记成今天的 afternoon,
   否则今天 14:30 真正的那一轮被当成「已完成」跳过(看门狗随后连报停摆)。
2. 进程被中断(睡眠/关机/超时被杀)留下的轮次记录永远没有结束时间,`bw status` 一直显示「运行中」。
3. 国能e购的额外主机写成 ("host")(少了逗号是字符串),白名单逐字符拆开,详情链接全被回退成入口页。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

import bidwatch.clock as clock
import bidwatch.engine as engine
import bidwatch.paths as paths
from bidwatch.sites.safety import allowed_hosts, url_allowed
from bidwatch.storage import db, repo

from test_engine import env  # noqa: F401  复用引擎测试的假站点与临时目录(tests 无 __init__,pytest 把本目录放进 sys.path)


class _Cfg:
    schedule_runs = ["08:30", "14:30"]


def test_slot_day_assigns_catch_up_run_to_previous_day():
    cfg = _Cfg()
    assert engine._slot_day(cfg, "afternoon", datetime(2026, 12, 14, 8, 34)) == "2026-12-13"
    assert engine._slot_day(cfg, "afternoon", datetime(2026, 12, 14, 14, 30)) == "2026-12-14"
    assert engine._slot_day(cfg, "morning", datetime(2026, 12, 14, 8, 39)) == "2026-12-14"
    assert engine._slot_day(cfg, "morning", datetime(2026, 12, 15, 0, 5)) == "2026-12-14"
    assert engine._slot_day(cfg, "unknown", datetime(2026, 12, 14, 8, 0)) == "2026-12-14"


def test_catch_up_run_does_not_consume_todays_slot(env, monkeypatch):  # noqa: F811
    # 次日 08:34 补跑昨天的 afternoon
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 14, 8, 34))
    assert engine.run_round(config=env, trigger="scheduled", slot="afternoon") == 0
    # 当天 14:30 的 afternoon 必须照常执行,而不是被当成已完成
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 14, 14, 30))
    assert engine.run_round(config=env, trigger="scheduled", slot="afternoon") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    days = sorted(r[0] for r in conn.execute("SELECT day FROM slots WHERE slot='afternoon'"))
    runs = conn.execute("SELECT COUNT(*) FROM runs WHERE slot='afternoon'").fetchone()[0]
    conn.close()
    assert days == ["2026-12-13", "2026-12-14"]
    assert runs == 2


def test_abandoned_run_is_closed_by_next_round(env):  # noqa: F811
    paths.ensure_runtime_dirs()
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    dead = repo.start_run(conn, trigger="scheduled", slot="morning", version="t")   # 进程被中断,没有 finish
    conn.close()

    assert engine.run_round(config=env, trigger="manual") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT finished_at, exit_code, sites_json FROM runs WHERE run_id=?", (dead,)).fetchone()
    assert row["finished_at"] and row["exit_code"] == 2 and "进程中断" in row["sites_json"]
    assert conn.execute("SELECT COUNT(*) FROM runs WHERE finished_at IS NULL").fetchone()[0] == 0
    conn.close()


def test_extra_hosts_given_as_plain_string():
    base = "https://www.neep.shop"
    host = "gd-prod.oss-cn-beijing.aliyuncs.com"
    assert host in allowed_hosts(base, host)
    assert url_allowed(f"https://{host}/upload/cms/article/inquireOne/1.html", base, host)
    assert not url_allowed("https://g/x", base, host)   # 不再逐字符拆成单字母主机


def test_neep_detail_host_is_whitelisted():
    from bidwatch.sites.neep import NeepAdapter
    meta = NeepAdapter.meta
    assert isinstance(meta.extra_hosts, tuple)
    assert url_allowed("https://gd-prod.oss-cn-beijing.aliyuncs.com/upload/cms/article/inquireOne/10259212.html",
                       meta.base_url, meta.extra_hosts)


def test_all_adapters_declare_extra_hosts_as_tuple():
    from bidwatch.sites import registry
    registry.auto_discover()
    for name, cls in registry.list_adapters().items():
        assert isinstance(cls.meta.extra_hosts, tuple), f"{name}.meta.extra_hosts 应为元组"
