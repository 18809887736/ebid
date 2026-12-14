"""代码评审(2026-12-12)各条发现的回归测试。"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

import pytest

import bidwatch.engine as engine
import bidwatch.paths as paths
import bidwatch.sites.registry as registry
from bidwatch import cli
from bidwatch.config import AppConfig, ConfigError, SiteConfig, load_config
from bidwatch.sites.base import NoticeItem, SiteAdapter, SiteMeta, StopNote


# ---------- 1. StopNote 链式写法 ----------

def test_stop_note_chaining_reports():
    notes: list[str] = []
    reason = StopNote({"note_stop": notes.append}, "招标公告").set("请求失败(HTTP 502)").finish(True, 3)
    assert reason == "请求失败(HTTP 502)" and notes == ["招标公告:请求失败(HTTP 502)"]


# ---------- 2. 负缓存带词库指纹 ----------

def test_negcache_is_invalidated_when_vocabulary_changes(tmp_path, monkeypatch):
    from bidwatch.storage import db, repo
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "t.db")
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    repo.negcache_add(conn, "sgcc", "n1", "正文已取未命中", vocab_hash="aaa")
    assert repo.negcache_has(conn, "sgcc", "n1", "aaa")
    assert not repo.negcache_has(conn, "sgcc", "n1", "bbb")     # 词库变了:旧记录失效,要重新取正文
    assert repo.negcache_has(conn, "sgcc", "n1")                 # 不带指纹的旧调用仍然成立
    assert repo.negcache_prune(conn, keep_days=120) == 0
    conn.execute("UPDATE negcache SET tried_at='2020-01-01T00:00:00'")
    conn.commit()
    assert repo.negcache_prune(conn, keep_days=120) == 1
    conn.close()


class PenAdapter(SiteAdapter):
    """标题只含概括词,正文含 AVC。"""
    meta = SiteMeta(name="fake", display_name="假站", base_url="http://fake", node="http")

    def __init__(self, config=None):
        self.detail_calls = 0

    async def scrape_list(self, ctx, window):
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="p1",
                       title="监控系统框架采购公告", url="http://fake/p1", pub_date="2026-12-10")

    async def scrape_detail(self, ctx, url):
        self.detail_calls += 1
        return "本项目包含 AVC 自动电压控制系统"


@dataclass(frozen=True)
class Cfg:
    pub_date_span_days: int = 30
    include: list = field(default_factory=lambda: ["avc"])
    batch_penetrate: list = field(default_factory=lambda: ["监控系统"])
    exclude: list = field(default_factory=list)
    sites: dict = field(default_factory=lambda: {"fake": SiteConfig(key="fake", name="假站", url="http://fake", enabled=True)})
    raw: dict = field(default_factory=dict)
    notify_enabled: bool = False

    def enabled_sites(self):
        return [s for s in self.sites.values() if s.enabled]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "bidwatch.db")
    monkeypatch.setattr(paths, "LOCK_PATH", tmp_path / "lock")
    monkeypatch.setattr(paths, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(paths, "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(paths, "SPOOL_DIR", tmp_path / "spool")
    monkeypatch.setitem(registry._REGISTRY, "fake", PenAdapter)
    yield Cfg()
    registry._REGISTRY.pop("fake", None)


def _first_baselined_round(cfg):
    """先跑一轮基线(该轮穿透命中记为 baselined),之后清掉公告,让后续断言只看新一轮。"""
    engine.run_round(config=cfg, trigger="manual")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()


# ---------- 2. 临时词库的手动轮不污染负缓存 ----------

def test_manual_keyword_round_does_not_poison_negcache(env):
    _first_baselined_round(env)
    conn = sqlite3.connect(paths.DB_PATH)
    # 基线轮的公告取正文后命中 AVC:命中的不进负缓存(负缓存只记「正文已取未命中」)
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 0
    conn.close()
    engine.run_round(config=env, trigger="manual", kw=["xyz"])              # 临时词:正文里没有 xyz
    conn = sqlite3.connect(paths.DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 0  # 不能把「不含 xyz」当成「未命中」记下来
    conn.close()
    engine.run_round(config=env, trigger="manual")                         # 正式轮:仍会取正文并命中
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT status, matched_by FROM notices").fetchall()
    assert [(r["status"], r["matched_by"]) for r in rows] == [("pending", "avc|正文")]
    conn.close()


# ---------- 3. partial 不推进最近成功时间 ----------

def _stop_reporting_adapter(notice_text: str, pub_date: str):
    class StopAdapter(PenAdapter):
        detail_calls = 0

        async def scrape_list(self, ctx, window):
            yield NoticeItem(site="fake", notice_type="招标公告", native_id="p1",
                             title="AVC 公告", url="http://fake/p1", pub_date=pub_date)
            ((ctx or {}).get("note_stop") or (lambda text: None))(notice_text)

    return StopAdapter


def test_partial_does_not_advance_last_ok(env, monkeypatch):
    today = time.strftime("%Y-%m-%d")
    week_ago = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    monkeypatch.setitem(registry._REGISTRY, "fake", _stop_reporting_adapter("招标公告:页数上限(3)", today))
    code = engine.run_round(config=env, trigger="scheduled", slot="morning")
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert code == 0 and row["status"] == "partial"
    # 窗口没被翻完:最近成功时间不能前移,否则下一轮就从最近 24 小时起算,漏掉的那段永远补不回来
    assert conn.execute("SELECT last_ok_at FROM site_health WHERE site='fake'").fetchone()[0] is None
    conn.close()
    monkeypatch.setitem(registry._REGISTRY, "fake", _stop_reporting_adapter("招标公告:页数上限(3)", week_ago))
    engine.run_round(config=env, trigger="scheduled", slot="afternoon")
    conn = sqlite3.connect(paths.DB_PATH)
    assert conn.execute("SELECT last_ok_at FROM site_health WHERE site='fake'").fetchone()[0] is not None
    conn.close()


# ---------- 4. 基线按站点判断 ----------

class BoomAdapter(PenAdapter):
    meta = SiteMeta(name="boom", display_name="坏站", base_url="http://boom", node="http")

    fail = True

    async def scrape_list(self, ctx, window):
        if BoomAdapter.fail:
            raise RuntimeError("临时故障")
        yield NoticeItem(site="boom", notice_type="招标公告", native_id="b1",
                       title="AGC 公告", url="http://boom/b1", pub_date="2026-12-10")


def test_baseline_is_per_site(env, monkeypatch):
    monkeypatch.setitem(registry._REGISTRY, "boom", BoomAdapter)
    BoomAdapter.fail = True
    cfg = AppConfig(pub_date_span_days=30, include=["avc", "agc"], batch_penetrate=["监控系统"], exclude=[],
                  sites={"fake": SiteConfig(key="fake", name="假站", url="http://fake", enabled=True),
                         "boom": SiteConfig(key="boom", name="坏站", url="http://boom", enabled=True)})
    assert engine.run_round(config=cfg, trigger="manual") == 2              # 首轮:坏站失败,别的站照常
    BoomAdapter.fail = False
    assert engine.run_round(config=cfg, trigger="manual") == 0              # 坏站的第一次成功轮:仍是它的基线轮
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    statuses = {r["site"]: r["status"] for r in conn.execute("SELECT site, status FROM notices")}
    assert statuses == {"fake": "baselined", "boom": "baselined"}    # 不能因为别的站先跑成功就把存量命中当成新公告
    conn.close()


def test_single_site_round_does_not_consume_baseline_for_other_sites(env, monkeypatch):
    monkeypatch.setitem(registry._REGISTRY, "boom", type("OkBoom", (BoomAdapter,), {"fail": False}))
    cfg = AppConfig(pub_date_span_days=30, include=["avc", "agc"], batch_penetrate=["监控系统"], exclude=[],
                  sites={"fake": SiteConfig(key="fake", name="假站", url="http://fake", enabled=True),
                         "boom": SiteConfig(key="boom", name="坏站", url="http://boom", enabled=True)})
    engine.run_round(config=cfg, trigger="manual", site="fake")            # 只跑了单站
    engine.run_round(config=cfg, trigger="manual")                      # 其余站的第一次成功轮仍是基线
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    statuses = {r["site"]: r["status"] for r in conn.execute("SELECT site, status FROM notices")}
    assert statuses.get("boom") == "baselined"
    conn.close()


# ---------- 7. ego 桥:中途失败即使已有部分行也算失败 ----------

def _fake_bridge(tmp_path, monkeypatch):
    from bidwatch.nodes import ego
    monkeypatch.setattr(ego, "_BRIDGE", tmp_path / "ego_bridge.mjs", raising=False)
    (tmp_path / "ego_bridge.mjs").write_text("// fake\n", encoding="utf-8")
    return ego


def test_ego_bridge_partial_failure_is_failure(tmp_path, monkeypatch):
    # 不再造假 .cmd(Linux 无法执行,Windows 上 echo 按 GBK 输出中文):直接替换子进程调用,两个平台都能跑
    import subprocess
    ego = _fake_bridge(tmp_path, monkeypatch)
    out = ('{"type":"row","page":1,"kw":"AVC","row":{"a":1}}\n'
           '{"type":"done","ok":false,"error":"查询失败"}\n')
    monkeypatch.setattr(ego.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=""))
    result = ego.run_task("cdt_portal", ["AVC"], exe="ego-browser", timeout_s=30)
    assert result.ok is False and result.error == "查询失败"
    assert len(result.rows) == 1          # 已拿到的部分行保留,但整体仍按失败处理


def test_ego_bridge_launch_oserror_is_failure(tmp_path, monkeypatch):
    ego = _fake_bridge(tmp_path, monkeypatch)

    def boom(cmd, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(ego.subprocess, "run", boom)
    result = ego.run_task("cdt_portal", ["AVC"], exe="ego-browser", timeout_s=30)
    assert result.ok is False and result.rows == []


# ---------- 8. 配置:词库必须是列表,数值错误要指明字段 ----------

def test_config_rejects_string_keywords_and_bad_integers(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("schedule:\n  runs: ['08:30']\nkeywords:\n  include: AVC\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="keywords.include 必须是列表"):
        load_config(p)
    p.write_text("schedule:\n  runs: ['08:30']\nkeywords:\n  include: [AVC]\n"
                 "notify:\n  smtp_primary: {host: x, port: '465 端口', sender: a, receiver: b}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="smtp_primary.port 必须是整数"):
        load_config(p)


# ---------- 9. 正文抓取有单条超时与总预算 ----------

class SlowDetailAdapter(PenAdapter):
    detail_calls = 0

    async def scrape_detail(self, ctx, url):
        SlowDetailAdapter.detail_calls += 1
        await asyncio.sleep(5)
        return "AVC"


def test_detail_fetch_has_item_timeout(env, monkeypatch):
    monkeypatch.setattr(engine, "DETAIL_ITEM_TIMEOUT_S", 0.5)
    monkeypatch.setattr(engine, "DETAIL_BUDGET_S", 30)
    monkeypatch.setitem(registry._REGISTRY, "fake", SlowDetailAdapter)
    started = time.monotonic()
    assert engine.run_round(config=env, trigger="manual") == 0
    assert time.monotonic() - started < 4          # 没有被 5 秒的慢详情拖住
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT new, status FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["new"] == 0 and row["status"] == "ok"   # 详情失败:不入库、不进负缓存,留到下一轮
    assert conn.execute("SELECT COUNT(*) FROM negcache").fetchone()[0] == 0
    conn.close()


class ManyPenAdapter(PenAdapter):
    detail_calls = 0

    async def scrape_list(self, ctx, window):
        for i in range(5):
            yield NoticeItem(site="fake", notice_type="招标公告", native_id=f"p{i}",
                         title=f"监控系统采购公告{i}", url=f"http://fake/p{i}", pub_date="2026-12-10")


def test_detail_fetch_has_total_budget(env, monkeypatch):
    monkeypatch.setattr(engine, "DETAIL_BUDGET_S", 0)    # 预算为 0:一条正文都不抓
    monkeypatch.setitem(registry._REGISTRY, "fake", ManyPenAdapter)
    assert engine.run_round(config=env, trigger="manual") == 0
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT matched, new FROM site_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["matched"] == 0 and row["new"] == 0
    conn.close()


# ---------- 10. 轮次兜底异常 ----------

def test_bad_from_date_is_rejected_cleanly(env, no_real_toast):
    assert engine.run_round(config=env, trigger="manual", from_date="2026/12/01") == 2
    # 日期格式在建库之前就被拒:库文件可能根本不存在;存在的话也不能有轮次记录
    if paths.DB_PATH.exists():
        conn = sqlite3.connect(paths.DB_PATH)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        conn.close()
    assert any("日期格式" in body for _, body in no_real_toast)


def test_unexpected_exception_records_failed_round(env, monkeypatch, no_real_toast):
    def boom(*args, **kwargs):
        raise RuntimeError("磁盘错误")
    monkeypatch.setattr(engine, "_run_site", boom)
    assert engine.run_round(config=env, trigger="scheduled", slot="morning") == 2
    conn = sqlite3.connect(paths.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT exit_code, finished_at, sites_json FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    assert row["exit_code"] == 2 and row["finished_at"] is not None and "磁盘错误" in row["sites_json"]
    conn.close()
    assert any("本轮执行出错" in body for _, body in no_real_toast)
