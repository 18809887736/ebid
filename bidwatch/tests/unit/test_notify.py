"""P2 通知层测试:FR-36 转义、台账语义(逐渠道补发)、引擎双失败退出码 3、spool 落盘。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import bidwatch.engine as engine
import bidwatch.paths as paths
import bidwatch.sites.registry as registry
from bidwatch.config import AppConfig, SmtpConfig, SiteConfig
from bidwatch.notify import spool
from bidwatch.notify.digest import build_daily_report, build_digest
from bidwatch.notify.mailer import Mailer
from bidwatch.sites.base import NoticeItem, SiteAdapter, SiteMeta
from bidwatch.storage import db, repo


# ---------- FR-36 内容安全 ----------

def test_digest_escapes_and_allows_https():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE t (title, url, site, notice_type, pub_date, deadline, matched_by, deadline_flag)")
    row = conn.execute("SELECT '<script>alert(1)</script>' AS title, 'javascript:alert(1)' AS url, "
                       "'chnenergy' AS site, '招标公告' AS notice_type, '2026-12-10' AS pub_date, "
                       "NULL AS deadline, 'avc|标题' AS matched_by, 1 AS deadline_flag").fetchone()
    html_part, _ = build_digest([row], {"chnenergy": "国能E招"})
    assert "<script>" not in html_part
    assert "javascript:" not in html_part          # 非 http(s) 链接不放行(FR-36)
    assert "【截止变更】" in html_part and "国能E招" in html_part


def test_https_link_survives():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE t (title, url, site, notice_type, pub_date, deadline, matched_by, deadline_flag)")
    row = conn.execute("SELECT 'x' AS title, 'https://a.b/c?d=1&f=2' AS url, 's' AS site, "
                       "'招标公告' AS notice_type, NULL AS pub_date, NULL AS deadline, "
                       "NULL AS matched_by, 0 AS deadline_flag").fetchone()
    html_part, _ = build_digest([row])
    assert "https://a.b/c?d=1&amp;f=2" in html_part


# ---------- 台账语义(DATA-24/FR-29/31) ----------

@dataclass(frozen=True)
class Cfg:
    notify_enabled: bool = True
    smtp_primary: SmtpConfig | None = SmtpConfig(provider="qq", host="smtp.qq.com", port=465,
                                                 ssl=True, sender="a@qq.com", receiver="me@qq.com")
    smtp_secondary: SmtpConfig | None = SmtpConfig(provider="163", host="smtp.163.com", port=465,
                                                   ssl=True, sender="b@163.com", receiver="me@163.com")
    schedule_runs: list = field(default_factory=lambda: ["08:30", "14:30"])
    pub_date_span_days: int = 30
    include: list = field(default_factory=lambda: ["avc"])
    batch_penetrate: list = field(default_factory=list)
    exclude: list = field(default_factory=list)
    sites: dict = field(default_factory=lambda: {"fake": SiteConfig(key="fake", name="假站",
                                                                    url="http://f", enabled=True)})
    raw: dict = field(default_factory=dict)

    def enabled_sites(self):
        return [s for s in self.sites.values() if s.enabled]


class FakeAdapter(SiteAdapter):
    meta = SiteMeta(name="fake", display_name="假站", base_url="http://fake", node="http")

    def __init__(self, config=None):
        pass

    async def scrape_list(self, ctx, window):
        yield NoticeItem(site="fake", notice_type="招标公告", native_id="1",
                         title="AVC 改造招标公告", url="http://fake/1", pub_date="2026-12-10")

    async def scrape_detail(self, ctx, url):
        return None


@pytest.fixture()
def mail_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(paths, "LOCK_PATH", tmp_path / "lock")
    monkeypatch.setattr(paths, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(paths, "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(paths, "SPOOL_DIR", tmp_path / "spool")
    monkeypatch.setattr(paths, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(paths, "ensure_runtime_dirs", lambda: None)
    registry._REGISTRY["fake"] = FakeAdapter
    cfg = Cfg()
    yield cfg
    registry._REGISTRY.pop("fake", None)


def test_ledger_partial_then_repair(mail_env, tmp_path: Path, monkeypatch):
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    k = repo.save_notice(conn, site="fake", notice_type="招标公告", native_id="1",
                         title="AVC 改造招标公告", url="http://fake/1")
    repo.mark_notified = repo.mark_notified  # noqa: 保持引用可读
    calls: list[str] = []

    def fake_send(cfg, password, receiver, subject, html_part, text_part):
        calls.append(cfg.provider)
        return not (cfg.provider == "163" and calls.count("163") == 1)   # 163 仅首次失败

    m = Mailer(mail_env, conn, sender_func=fake_send)
    # 渠道凭据来自 DPAPI 库——测试环境直接注入 channels(绕过 secrets)
    monkeypatch.setattr(Mailer, "_channels",
                        lambda self: [("smtp_primary", self.config.smtp_primary, "pw"),
                                      ("smtp_secondary", self.config.smtp_secondary, "pw")])
    status, dual_fail, results = m.send_pending()
    assert status == "partial" and dual_fail is False
    assert results == {"smtp_primary": True, "smtp_secondary": False}
    assert repo.get_pending(conn)  # 未全渠道成功 → 仍待发(FR-29)
    n_before = len(calls)

    status2, dual_fail2, results2 = m.send_pending()
    assert status2 == "sent" and results2 == {"smtp_primary": True, "smtp_secondary": True}
    assert len(calls) == n_before + 1   # qq 渠道没重发(台账跳过),163 只补发一次(FR-31)
    assert not repo.get_pending(conn)   # 全渠道成功 → notified
    conn.close()


def test_engine_dual_fail_exit3_and_spool(mail_env, tmp_path: Path, monkeypatch):
    engine.run_round(config=mail_env, trigger="manual")   # 首轮基线,无 pending
    conn = sqlite3.connect(paths.DB_PATH)
    conn.execute("DELETE FROM notices")
    conn.commit()
    conn.close()

    from bidwatch.notify.mailer import Mailer
    monkeypatch.setattr(Mailer, "send_pending",
                        lambda self, **kw: ("dual_fail", True, {"smtp_primary": False, "smtp_secondary": False}))
    code = engine.run_round(config=mail_env, trigger="scheduled", slot="afternoon")
    assert code == 3   # FR-40:邮件双失败取 3
    spools = list(paths.SPOOL_DIR.glob("*.json"))
    assert spools, "双失败必须落盘(DATA-13)"
    payload = json.loads(spools[0].read_text(encoding="utf-8"))
    assert payload["reason"] and payload["pending"]


def test_build_message_sender_display_name():
    """发件人显示名:RFC 2047 编码在邮件头里,解码后为「bidwatch 监控 <地址>」。"""
    from email.header import decode_header, make_header

    from bidwatch.config import SmtpConfig
    from bidwatch.notify.mailer import DEFAULT_SENDER_NAME, build_message
    cfg = SmtpConfig(provider="qq", host="smtp.qq.com", port=465, ssl=True,
                     sender="a@qq.com", receiver="a@qq.com")
    msg = build_message(cfg, "a@qq.com", "主题", "<p>x</p>", "x")
    assert str(make_header(decode_header(msg["From"]))) == f"{DEFAULT_SENDER_NAME} <a@qq.com>"
    raw = msg.as_string()
    assert "=?utf-8?b?" in raw and "<a@qq.com>" in raw


def test_agently_fallback_when_smtp_down_no_spam(mail_env, tmp_path: Path, monkeypatch):
    """D-22 单通道 SMTP + 过渡通道并存:SMTP 全挂时 agently 先行送达未送达的公告,
    公告仍待 SMTP 补发;agently 已送达的不再重发(防每轮刷屏)。"""
    import bidwatch.notify.mailer as mailer_mod
    cfg = Cfg(raw={"notify": {"agently_interim": True, "agently_receiver": "me@qq.com"}})
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    repo.save_notice(conn, site="fake", notice_type="招标公告", native_id="f1",
                     title="AVC 公告", url="http://fake/f1")
    monkeypatch.setattr(Mailer, "_channels",
                        lambda self: [("smtp_primary", self.config.smtp_primary, "pw")])
    calls: list[str] = []

    def fake_agently(receiver, subject, html_part, exe=None):
        calls.append(receiver)
        return True
    monkeypatch.setattr(mailer_mod, "agently_send", fake_agently)

    m = Mailer(cfg, conn, sender_func=lambda *a, **k: False)   # SMTP 全部失败
    status, dual_fail, results = m.send_pending()
    # 备援把该发的都发出去了:不算双失败,但要标出「主通道坏了」,由引擎每天提醒一次去修
    assert status == "sent_via_fallback" and dual_fail is False
    assert results.get("_fallback_ok") is True
    assert calls == ["me@qq.com"]                            # 备援已先行送达
    assert repo.delivered_keys(conn, "agently", "me@qq.com")  # 台账有记录
    assert repo.get_pending(conn)                            # 公告仍待发,等 SMTP 补发
    m.send_pending()
    assert calls == ["me@qq.com"]                            # 第二轮不重复投递
    conn.close()


def test_daily_report_fields(mail_env, tmp_path: Path):
    conn = db.connect(paths.DB_PATH)
    db.init_schema(conn)
    rid = repo.start_run(conn, trigger="manual", slot=None, version="0.1.0")
    conn.execute("INSERT INTO site_runs (run_id, site, ok, scanned, matched, new, status) "
                 "VALUES (?, 'fake', 0, 100, 2, 2, 'ok')", (rid,))
    conn.commit()
    html_part, text_part = build_daily_report(conn, datetime.now().strftime("%Y-%m-%d"))
    assert "假站" not in html_part and "fake" in html_part
    assert "待发积压" in html_part and "磁盘余量" in html_part
    assert "看门狗" in html_part and "看门狗" in text_part
    conn.close()


def test_spool_write(mail_env, tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE t (title, url, site, pub_date, deadline)")
    row = conn.execute("SELECT '标题' AS title, 'http://x' AS url, 's' AS site, "
                       "NULL AS pub_date, NULL AS deadline").fetchone()
    p = spool.write_spool([row], {"smtp_primary": False})
    assert p.exists() and json.loads(p.read_text(encoding="utf-8"))["pending"][0]["title"] == "标题"


from datetime import datetime  # noqa: E402  (文件底部导入以保持上方用例紧凑)
