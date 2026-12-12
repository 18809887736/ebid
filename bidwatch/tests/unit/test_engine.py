"""P1 引擎集成测试:假适配器跑通 采集→匹配→入库→基线→退出码(不打真站)。"""

from __future__ import annotations

import sqlite3
import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import AsyncIterator

import pytest

import bidwatch.engine as engine
import bidwatch.paths as paths
import bidwatch.sites.registry as registry
from bidwatch.config import AppConfig, SiteConfig
from bidwatch.sites.base import NoticeItem, SiteAdapter, SiteMeta
from bidwatch.storage import db
from bidwatch.windows import Window


@dataclass(frozen=True)
class Cfg:
    schedule_runs: list = field(default_factory=lambda: ["08:30", "14:30"])
    pub_date_span_days: int = 30
    include: list = field(default_factory=lambda: ["avc", "agc"])
    batch_penetrate: list = field(default_factory=lambda: ["二次设备"])
    exclude: list = field(default_factory=lambda: ["保洁"])
    sites: dict = field(default_factory=dict)
    raw: dict = field(default_factory=lambda: {"nodes": {"ego": {"exe": "ego-browser"}}})

    def enabled_sites(self):
        return [s for s in self.sites.values() if s.enabled]


class FakeAdapter(SiteAdapter):
    meta = SiteMeta(name="fake", display_name="假站", base_url="http://fake", node="http")

    def __init__(self, config=None):
        pass

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="1",
                         title="某电厂 AVC 系统改造招标公告", url="http://fake/1", pub_date="2026-12-09")
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="2",
                         title="食堂保洁服务招标公告", url="http://fake/2", pub_date="2026-12-09")
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="3",
                         title="二次设备框架采购公告", url="http://fake/3", pub_date="2026-12-09")
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="4",
                         title="办公楼物业管理招标", url="http://fake/4", pub_date="2026-12-09")

    async def scrape_detail(self, ctx, url):
        return "本项目含 AVC 自动电压控制系统建设" if url.endswith("3") else None


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(paths, "LOCK_PATH", tmp_path / "lock")
    monkeypatch.setattr(paths, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(paths, "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(paths, "SPOOL_DIR", tmp_path / "spool")

    @dataclass(frozen=True)
    class FakeSite(SiteConfig):
        pass

    registry._REGISTRY["fake"] = FakeAdapter
    cfg = AppConfig(
        schedule_runs=["08:30", "14:30"], pub_date_span_days=30,
        include=["avc", "agc"], batch_penetrate=["二次设备"], exclude=["保洁"],
        sites={"fake": SiteConfig(key="fake", name="假站", url="http://fake", enabled=True)},
    )
    yield cfg
    registry._REGISTRY.pop("fake", None)


def test_first_run_is_baseline(env, tmp_path: Path):
    code = engine.run_round(config=env, trigger="manual")
    assert code == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT title, status FROM notices ORDER BY title").fetchall()
    # 首轮基线:AVC 命中与穿透命中都建档为 baselined;保洁/物业被排除不入库
    statuses = {(r["title"][:6], r["status"]) for r in rows}
    assert ("某电厂 AV", "baselined") in statuses
    assert all("保洁" not in r["title"] and "物业" not in r["title"] for r in rows)
    # 二次设备条目:穿透命中 AVC → 建档
    assert any("二次设备" in r["title"] and r["status"] == "baselined" for r in rows)
    assert conn.execute("SELECT value FROM kv WHERE key='baseline_done'").fetchone() is not None
    # site_runs 的 run_id 必须是本轮(日报按 run_id 关联轮次)
    sr = conn.execute("SELECT run_id, site, status FROM site_runs").fetchall()
    assert sr and all(r["site"] == "fake" and r["status"] == "ok" for r in sr)
    run = conn.execute("SELECT run_id FROM runs WHERE run_id = ?", (sr[0]["run_id"],)).fetchone()
    assert run is not None
    conn.close()


def test_second_run_marks_pending(env, tmp_path: Path):
    engine.run_round(config=env, trigger="manual")   # 基线
    # 清掉已有公告,模拟"第二轮来了新公告"
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()
    code = engine.run_round(config=env, trigger="scheduled", slot="morning")
    assert code == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT status FROM notices").fetchall()
    assert rows and all(r["status"] == "pending" for r in rows)   # 非首轮:pending(待 P2 发信)
    assert conn.execute("SELECT 1 FROM slots WHERE slot='morning'").fetchone() is not None
    conn.close()


def test_window_override_from_date(env):
    code = engine.run_round(config=env, trigger="manual", from_date="2026-11-01")
    assert code == 0


def test_gray_site_records_but_never_pends(env):
    """03 §10 第 5 步:灰度站(sites.<key>.gray)的命中只记录为 gray,不进待发队列、不发信。"""
    from bidwatch.config import AppConfig, SiteConfig
    engine.run_round(config=env, trigger="manual")            # 首轮基线
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()
    gray = AppConfig(schedule_runs=["08:30"], pub_date_span_days=30, include=["avc", "agc"],
                     batch_penetrate=["二次设备"], exclude=["保洁"],
                     sites={"fake": SiteConfig(key="fake", name="假站", url="http://fake",
                                               enabled=True, gray=True)})
    assert engine.run_round(config=gray, trigger="scheduled", slot="afternoon") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert {r["status"] for r in conn.execute("SELECT status FROM notices")} == {"gray"}
    assert conn.execute("SELECT COUNT(*) FROM notices WHERE status='pending'").fetchone()[0] == 0
    conn.close()

def test_engine_flags_dead_watchdog_once_a_day(env, no_real_toast):
    """看门狗没有心跳时,巡检轮次发一次桌面提醒并记日期;同一天不重复(它自己停了也要有人知道)。"""
    conn = sqlite3.connect(paths.DB_PATH)
    db.init_schema(conn)
    note = engine._check_watchdog_heartbeat(conn)
    assert note and "看门狗" in note and "从未运行" in note
    assert no_real_toast and no_real_toast[0][0] == "bidwatch 看门狗未运行"
    assert engine._check_watchdog_heartbeat(conn) is None      # 当日已提醒
    assert len(no_real_toast) == 1
    conn.close()


def test_search_hit_does_not_override_exclude(env, monkeypatch):
    """FR-17 优先于 FR-20:站内搜索命中的条目标题含排除词时仍然丢弃,不得以「搜索命中」放行。"""

    class SearchHitAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="s1",
                             title="AVC 系统保洁服务", url="http://fake/s1", pub_date="2026-12-10",
                             search_hit=True)
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="s2",
                             title="标题被截断的搜索…", url="http://fake/s2", pub_date="2026-12-10",
                             search_hit=True)

    monkeypatch.setitem(registry._REGISTRY, "fake", SearchHitAdapter)
    assert engine.run_round(config=env, trigger="manual") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    titles = {r[0] for r in conn.execute("SELECT title FROM notices")}
    conn.close()
    assert "标题被截断的搜索…" in titles and all("保洁" not in t for t in titles)

def test_site_alert_after_two_failures_throttled_and_recovery(env, monkeypatch, no_real_toast):
    """设计稿 §9.1:连续 2 轮失败才告警、24h 至多一封、恢复时通知一次;失败原因区分 blocked 与 error(RR-08)。"""
    import dataclasses

    from bidwatch.notify.mailer import Mailer

    class BoomAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            raise RuntimeError("三个静态列表全部被瑞数挑战,疑似会话未建立")
            yield  # noqa: F701  (使本函数成为异步生成器,与真实适配器一致)

    monkeypatch.setattr(Mailer, "_channels", lambda self: [])   # 测试里不接真实邮件渠道
    sent: list[str] = []
    monkeypatch.setattr(Mailer, "send_notice_mail",
                        lambda self, subject, html_part, text_part: sent.append(subject) or True)
    cfg = dataclasses.replace(env, notify_enabled=True)

    monkeypatch.setitem(registry._REGISTRY, "fake", BoomAdapter)
    engine.run_round(config=cfg, trigger="manual")            # 第 1 轮失败:不告警
    assert sent == []
    engine.run_round(config=cfg, trigger="manual")            # 第 2 轮失败:告警一封
    assert len(sent) == 1 and "站点告警" in sent[0] and sent[0].endswith("(blocked)")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT status FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()[0] == "blocked"
    assert tuple(conn.execute("SELECT consec_fail, last_alert_kind FROM site_health WHERE site='fake'").fetchone()) == (2, "alerting")
    engine.run_round(config=cfg, trigger="manual")            # 第 3 轮失败:24 小时内不重复
    assert len(sent) == 1
    conn.close()

    monkeypatch.setitem(registry._REGISTRY, "fake", FakeAdapter)
    engine.run_round(config=cfg, trigger="manual")            # 恢复:通知一次并清除告警状态
    assert len(sent) == 2 and "站点恢复" in sent[1]
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT last_alert_kind FROM site_health WHERE site='fake'").fetchone()[0] is None
    conn.close()
    engine.run_round(config=cfg, trigger="manual")            # 之后不再重复恢复通知
    assert len(sent) == 2


def test_broken_config_exits_2_and_toasts(env, tmp_path: Path, no_real_toast):
    """RR-09/FR-41:配置写坏不拖垮进程,但要有不依赖邮件的出口。"""
    bad = tmp_path / "bad.yaml"
    bad.write_text("schedule:\n  runs: [8:30]\nkeywords:\n  include: [AVC]\n", encoding="utf-8")
    assert engine.run_round(cfg_path=bad, config=None) == 2
    assert no_real_toast and no_real_toast[-1][0] == "bidwatch"


def test_classify_site_error():
    assert engine.classify_site_error("华电三个静态列表全部未取得…按 blocked 上报") == "blocked"
    assert engine.classify_site_error("ego 桥(华能)失败: 华能首页 30 秒内未加载出内容(疑似未过防护)") == "blocked"
    assert engine.classify_site_error("NameError: name 'x' is not defined") == "error"
    assert engine.classify_site_error("TimeoutError: 超时(>240s)") == "error"
    assert engine.classify_site_error("") == "error"

def test_deadline_change_requeues_notified_notice(env, monkeypatch, no_real_toast):
    """FR-28/DATA-11:已通知公告的截止时间变了 → 回到待发并标注「截止变更」;
    新值为空(适配器没取到)或只是写法不同都不算变化;送达台账要清掉,否则重发会被当成已送达。"""
    from bidwatch.notify.mailer import Mailer
    from bidwatch.storage import repo

    class TimedAdapter(FakeAdapter):
        deadline = "2026-12-20 17:00:00"

        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="t1",
                             title="AVC 公告", url="http://fake/t1", pub_date="2026-12-10",
                             deadline=TimedAdapter.deadline)

    monkeypatch.setattr(Mailer, "_channels", lambda self: [])
    monkeypatch.setitem(registry._REGISTRY, "fake", TimedAdapter)
    cfg = dataclasses_replace(env, notify_enabled=True)
    engine.run_round(config=cfg, trigger="manual")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    key = conn.execute("SELECT dedup_key FROM notices").fetchone()[0]
    repo.mark_notified(conn, [key])
    repo.record_delivery(conn, [key], "smtp_primary", "me@example.com", success=True)

    def row():
        return conn.execute("SELECT status, deadline, deadline_flag FROM notices WHERE dedup_key=?",
                            (key,)).fetchone()

    TimedAdapter.deadline = None                       # 没取到截止时间:不算变化
    engine.run_round(config=cfg, trigger="manual")
    assert tuple(row()) == ("notified", "2026-12-20 17:00:00", 0)
    TimedAdapter.deadline = "2026-12-20T17:00:00"      # 同一时刻的另一种写法:不算变化
    engine.run_round(config=cfg, trigger="manual")
    assert tuple(row()) == ("notified", "2026-12-20 17:00:00", 0)
    TimedAdapter.deadline = "2026-12-25 09:00"         # 真的变了
    engine.run_round(config=cfg, trigger="manual")
    got = row()
    assert tuple(got)[:2] == ("pending", "2026-12-25 09:00") and got["deadline_flag"] == 1
    assert repo.delivered_keys(conn, "smtp_primary", "me@example.com") == set()
    conn.close()


def test_no_mail_channel_is_a_failure(env, monkeypatch, no_real_toast):
    """RR-05/OPS-06:通知已开启却没有任何可用邮件通道 → 按邮件故障处理(退出码 3 + 桌面提醒),不当正常轮次。"""
    from bidwatch.notify.mailer import Mailer

    monkeypatch.setattr(Mailer, "_channels", lambda self: [])
    engine.run_round(config=env, trigger="manual")            # 通知关闭时不算故障
    assert not any("邮件通道" in body for _, body in no_real_toast)
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()
    assert engine.run_round(config=dataclasses_replace(env, notify_enabled=True),
                            trigger="manual") == 3
    assert any("邮件通道" in body for _, body in no_real_toast)


def dataclasses_replace(cfg, **changes):
    import dataclasses
    return dataclasses.replace(cfg, **changes)

def test_detail_failure_is_retried_next_round(env, monkeypatch):
    """ACC-15/FR-21/22:正文抓取失败不记负缓存,下一轮重试;取到且未命中才进负缓存。"""

    class PenAdapter(FakeAdapter):
        detail_ok = False
        detail_calls = 0

        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="p1",
                             title="二次设备框架采购公告", url="http://fake/p1", pub_date="2026-12-10")

        async def scrape_detail(self, ctx, url):    # type: ignore[override]
            PenAdapter.detail_calls += 1
            return "本项目包含 AVC 自动电压控制系统" if PenAdapter.detail_ok else None

    monkeypatch.setitem(registry._REGISTRY, "fake", PenAdapter)
    engine.run_round(config=env, trigger="manual")            # 首轮:正文取不到 → 不入库、不进负缓存
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert PenAdapter.detail_calls == 1
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 0
    conn.close()

    PenAdapter.detail_ok = True
    engine.run_round(config=env, trigger="manual")            # 下一轮重试成功 → 命中入库
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert PenAdapter.detail_calls == 2
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 1
    conn.close()

def test_unreadable_body_site_admits_batch_titles_with_marker(env, monkeypatch):
    """G-01/FR-19:站点没有可读正文(国网:招标内容在须登录的附件里)时,标题只含概括词的公告照常入库并标注
    「正文未获取」,不进负缓存;有可读正文的站点仍是「正文未命中 → 不通知」;keywords.notify_when_body_unreadable 可关。"""

    class MetaOnlyAdapter(FakeAdapter):
        meta = SiteMeta(name="fake", display_name="假站", base_url="http://fake", node="http",
                        body_access="metadata")

        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="m1",
                             title="某公司数字化项目新增第二次设备公开招标采购公告", url="http://fake/m1",
                             pub_date="2026-12-10")

        async def scrape_detail(self, ctx, url):    # type: ignore[override]
            return "首页 > 招标采购 > 某公司数字化项目新增第二次设备公开招标采购公告 采购项目状态 正在招标"

    monkeypatch.setitem(registry._REGISTRY, "fake", MetaOnlyAdapter)
    engine.run_round(config=env, trigger="manual")            # 基线
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()

    engine.run_round(config=env, trigger="manual")            # 默认放行并标注
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT matched_by FROM notices").fetchone()
    assert row is not None and row[0] == "二次设备|正文未获取"
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 0
    conn.execute("DELETE FROM notices")
    conn.execute("DELETE FROM negcache")
    conn.commit()
    conn.close()

    off = dataclasses_replace(env, notify_when_body_unreadable=False)
    engine.run_round(config=off, trigger="manual")            # 关掉开关:不通知,进负缓存
    conn = sqlite3.connect(paths.DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 1
    conn.close()

def test_untrusted_content_is_sanitised_and_urls_whitelisted(env, monkeypatch):
    """NFR-16/17(红线):标题里的控制字符被清掉;白名单外的链接与 javascript: 链接回退为入口页。"""

    class DirtyAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="d1",
                             title="AVC\u200b 系统\x00招标公告", url="javascript:alert(1)", pub_date="2026-12-10")
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="d2",
                             title="AGC 公告", url="https://evil.example/x", pub_date="2026-12-10")
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="d3",
                             title="\u202eAVC\x01\x02", url="http://fake/d3", pub_date="2026-12-10")

    monkeypatch.setitem(registry._REGISTRY, "fake", DirtyAdapter)
    assert engine.run_round(config=env, trigger="manual") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    rows = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT native_id, title, url FROM notices")}
    conn.close()
    assert rows["d1"] == ("AVC 系统招标公告", "http://fake")
    assert rows["d2"] == ("AGC 公告", "http://fake")
    assert rows["d3"] == ("AVC", "http://fake/d3")


def _stop_reporting_adapter(notice_text: str, pub_date: str):
    class StopAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="s1",
                             title="AVC 公告", url="http://fake/s1", pub_date=pub_date)
            if notice_text:
                ((ctx or {}).get("note_stop") or (lambda text: None))(notice_text)

    return StopAdapter


def test_page_limit_is_reported_only_when_it_cuts_the_window(env, monkeypatch):
    """FR-16:到达页数上限且窗口内更早的公告没翻到 → partial(日报带 ⚠);
    翻到的公告已早于窗口起点 → 窗口已覆盖,不算漏采。停止原因记进 site_runs。"""
    conn = sqlite3.connect(paths.DB_PATH)
    db.init_schema(conn)
    conn.close()
    today = datetime.now().strftime("%Y-%m-%d")
    week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

    monkeypatch.setitem(registry._REGISTRY, "fake", _stop_reporting_adapter("招标公告:页数上限(3)", today))
    engine.run_round(config=env, trigger="manual")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, stop_reason, error FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["status"] == "partial" and row["stop_reason"] == "招标公告:页数上限(3)"
    assert "可能漏采" in row["error"]
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()

    monkeypatch.setitem(registry._REGISTRY, "fake", _stop_reporting_adapter("招标公告:页数上限(3)", week_ago))
    engine.run_round(config=env, trigger="manual")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT status FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()[0] == "ok"
    conn.close()


def test_failed_category_request_is_not_a_quiet_day(env, monkeypatch):
    """RR-08/FR-16:请求失败不能被当成真空窗。有条目但部分类目失败 → partial(日报带 ⚠);
    一条都没取到、原因是请求失败 → error,计入连续失败。"""
    monkeypatch.setitem(registry._REGISTRY, "fake", _stop_reporting_adapter("招标公告:请求失败(HTTP 502)", "2026-12-10"))
    assert engine.run_round(config=env, trigger="manual") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, error FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["status"] == "partial" and "请求失败" in row["error"]
    conn.close()

    class NothingAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            ((ctx or {}).get("note_stop") or (lambda text: None))("招标公告:请求失败(HTTP 502)")
            if False:
                yield

    monkeypatch.setitem(registry._REGISTRY, "fake", NothingAdapter)
    assert engine.run_round(config=env, trigger="manual") == 2   # 站点失败:退出码 2
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, error FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["status"] == "error" and "请求失败" in row["error"]
    assert conn.execute("SELECT consec_fail FROM site_health WHERE site='fake'").fetchone()[0] == 1
    conn.close()


def test_site_timeout_skips_only_that_site(env, monkeypatch):
    """FR-14:某个站采集超过自己的超时时间 → 只跳过该站并计失败,整轮照常结束。"""

    class SlowAdapter(FakeAdapter):
        meta = SiteMeta(name="slow", display_name="慢站", base_url="http://slow", node="http", timeout_s=1)

        async def scrape_list(self, ctx, window):   # type: ignore[override]
            await asyncio.sleep(30)
            yield NoticeItem(site="slow", notice_type="招标公告", native_id="x",
                             title="AVC 公告", url="http://slow/x", pub_date="2026-12-10")

    monkeypatch.setitem(registry._REGISTRY, "slow", SlowAdapter)
    slow = dataclasses_replace(env, sites={
        "fake": env.sites["fake"],
        "slow": SiteConfig(key="slow", name="慢站", url="http://slow", enabled=True),
    })
    started = time.monotonic()
    code = engine.run_round(config=slow, trigger="manual")
    assert time.monotonic() - started < 15          # 没有被慢站拖满 30 秒
    assert code == 2                                 # 慢站失败 → 退出码 2;另一站照常处理
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = {r["site"]: dict(r) for r in conn.execute("SELECT site, status, error FROM site_runs")}
    assert rows["slow"]["status"] == "error" and "超时" in rows["slow"]["error"]
    assert rows["fake"]["status"] == "ok"
    conn.close()


def _runs_count() -> int:
    conn = sqlite3.connect(paths.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    finally:
        conn.close()


def test_scheduled_slot_runs_once_a_day_across_days(env, monkeypatch):
    """FR-02:同一槽位每天只算一次;跨天后同一槽位重新执行(NFR-23:时间注入)。"""
    import bidwatch.clock as clock

    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 11, 9, 0))
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 0
    first = _runs_count()
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 0   # 当日再次触发:跳过
    assert _runs_count() == first

    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 12, 9, 0))
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 0   # 次日:重新执行
    assert _runs_count() == first + 1
    conn = sqlite3.connect(paths.DB_PATH)
    days = sorted(r[0] for r in conn.execute("SELECT day FROM slots WHERE slot='morning'"))
    conn.close()
    assert days == ["2026-12-11", "2026-12-12"]


def test_daily_report_is_sent_once_a_day(env, monkeypatch):
    """FR-32:日报随当日首轮发出,当天后续轮次不重复;次日再发(NFR-23:时间注入)。"""
    import bidwatch.clock as clock
    from bidwatch.notify.mailer import Mailer

    subjects: list[str] = []

    def fake_send_pending(self, extra_html="", extra_text="", subject_suffix=""):
        subjects.append(subject_suffix)
        return "sent", False, {}

    monkeypatch.setattr(Mailer, "send_pending", fake_send_pending)
    cfg = dataclasses_replace(env, notify_enabled=True)
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 11, 9, 0))
    engine.run_round(config=cfg, trigger="scheduled", slot="morning")
    engine.run_round(config=cfg, trigger="scheduled", slot="afternoon")
    assert subjects == [" + 日报", ""]
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 12, 9, 0))
    engine.run_round(config=cfg, trigger="scheduled", slot="morning")
    assert subjects[-1] == " + 日报"


def test_early_return_without_items_reports_failure(env, monkeypatch):
    """回归(2026-12-12 实测):适配器「会话没建立就提前返回」不能被当成真空窗。"""
    calls: list[str] = []

    class NoSessionAdapter(FakeAdapter):
        async def scrape_list(self, ctx, window):   # type: ignore[override]
            ((ctx or {}).get("note_stop") or calls.append)("门户:请求失败(门户打不开: ConnectTimeout)")
            if False:
                yield

    monkeypatch.setitem(registry._REGISTRY, "fake", NoSessionAdapter)
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 2
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, error, stop_reason FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["status"] == "error" and "门户打不开" in row["error"] and row["stop_reason"]
    conn.close()


def test_zero_rows_below_floor_is_not_a_quiet_day(env, monkeypatch):
    """RR-08:请求都成功却一条都解析不到、低于该站正常时的下限 → 失败(疑似改版或被拦截),不是真空窗;
    没设下限的站点仍按真空窗处理。"""

    def make(min_rows: int):
        class QuietAdapter(FakeAdapter):
            meta = SiteMeta(name="fake", display_name="假站", base_url="http://fake", node="http",
                            min_rows=min_rows)

            async def scrape_list(self, ctx, window):   # type: ignore[override]
                if False:
                    yield

        return QuietAdapter

    monkeypatch.setitem(registry._REGISTRY, "fake", make(min_rows=5))
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 2
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, error FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["status"] == "error" and "结构校验失败" in row["error"] and "不少于 5 条" in row["error"]
    assert conn.execute("SELECT consec_fail FROM site_health WHERE site='fake'").fetchone()[0] == 1
    conn.close()

    monkeypatch.setitem(registry._REGISTRY, "fake", make(min_rows=0))
    assert engine.run_round(config=env, trigger="scheduled", slot="afternoon") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    assert conn.execute("SELECT status FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()[0] == "empty"
    conn.close()
