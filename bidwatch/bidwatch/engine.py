"""一轮编排(设计稿 §3/§7)。

流程:锁 → 配置 → 槽位幂等 → 逐站(采集 → 噪音过滤 → 跨度过滤 → 匹配/穿透 → 去重入库)
→ 槽位 → 每日备份 → 退出码。首轮自动基线(FR-35)。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from . import baseline, classify, exitcodes, paths, windows
from . import clock
from .config import AppConfig, ConfigError, SiteConfig, load_config
from .lock import RoundLock
from .logsetup import setup_logging
from .matcher import KeywordMatcher, MatchResult
from .sites import registry, safety
from .sites.base import NoticeItem
from .sites.http import new_session
from .storage import backup, db, repo

log = logging.getLogger("bidwatch.engine")

LOCK_WAIT_S = 300.0  # §3.2:拿不到锁最多等 5 分钟,超时退出码 4
MAX_CONTENT_CHARS = 20000


@dataclass
class SiteOutcome:
    key: str
    status: str = "ok"          # ok | empty | blocked | error | partial
    scanned: int = 0
    matched: int = 0
    new: int = 0
    skipped_noise: int = 0
    skipped_span: int = 0
    skipped_seen: int = 0
    skipped_negcache: int = 0
    deadline_changes: int = 0
    baselined: bool = False        # 本站本轮处于首轮基线(FR-35)
    stop_reasons: list[str] = field(default_factory=list)   # 各类目的翻页停止原因(FR-16、DATA-03)
    detail_fail: int = 0
    pages: int = 0
    error: str | None = None
    extras: dict = field(default_factory=dict)

    def alerting(self) -> bool:
        return self.status in ("error", "blocked")


def _slot_day(config, slot: str, now: datetime) -> str:
    """槽位归属日(FR-02):还没到该槽今天的触发时刻,说明这是任务计划补跑的昨天的槽位。
    槽位名不在 config.schedule.runs 里(或配置缺失)时按今天算。"""
    from .schedule import slot_names
    runs = [str(t) for t in (getattr(config, "schedule_runs", None) or [])]
    try:
        h, m = map(int, runs[slot_names(runs).index(slot)].split(":"))
    except (ValueError, IndexError):
        return now.strftime("%Y-%m-%d")
    if (now.hour, now.minute) < (h, m):
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return now.strftime("%Y-%m-%d")


_current_run_id: str | None = None   # 本进程正在执行的轮次;兜底异常时用它把轮次标成失败而不是永远「运行中」


def run_round(cfg_path: Path | None = None, *, trigger: str = "manual", slot: str | None = None,
              site: str | None = None, kw: list[str] | None = None, from_date: str | None = None,
              config: AppConfig | None = None) -> int:
    """执行一轮,返回退出码(FR-40)。site/kw/from_date 为手动轮选项(FR-07)。

    任何没有预料的异常都转成退出码 2:轮次记录为失败(不会停在「运行中」),并弹桌面提醒。
    """
    global _current_run_id
    log = setup_logging()
    paths.ensure_runtime_dirs()
    registry.auto_discover()
    if from_date:
        try:
            datetime.strptime(from_date[:10], "%Y-%m-%d")
        except ValueError:
            message = f"--from 的日期格式应为 YYYY-MM-DD,得到:{from_date!r}"
            log.error("[参数错误] %s", message)
            _toast(f"参数错误,本轮未执行:{message}")
            return exitcodes.ALERT
    _current_run_id = None
    try:
        return _run_round_impl(cfg_path, trigger=trigger, slot=slot, site=site, kw=kw,
                             from_date=from_date, config=config)
    except Exception as e:   # 兜底:凭据解密失败、磁盘错误等没有预料到的异常
        log.exception("一轮执行中出现没有预料的异常")
        message = f"{type(e).__name__}: {e}"[:200]
        try:
            conn = db.connect(paths.DB_PATH)
            db.init_schema(conn)
            run_id = _current_run_id or repo.start_run(conn, trigger=trigger, slot=slot, version=__version__)
            repo.finish_run(conn, run_id, exitcodes.ALERT, sites_summary={"error": message})
            conn.close()
        except Exception:
            log.exception("失败轮次记录失败")
        _toast(f"本轮执行出错,已按退出码 2 结束:{message}")
        return exitcodes.ALERT


def _run_round_impl(cfg_path: Path | None = None, *, trigger: str = "manual", slot: str | None = None,
                   site: str | None = None, kw: list[str] = None, from_date: str | None = None,
                   config: AppConfig | None = None) -> int:
    global _current_run_id
    log = setup_logging()
    paths.ensure_runtime_dirs()
    registry.auto_discover()

    if config is None:
        try:
            config = load_config(cfg_path or paths.CONFIG_PATH)
        except ConfigError as e:
            log.error("[配置错误] %s", e)
            _toast(f"配置错误,本轮未执行:{str(e)[:170]}")   # FR-41:关键故障要有不依赖邮件的出口
            return exitcodes.ALERT

    lock = RoundLock(paths.LOCK_PATH)
    with lock.acquire(wait_s=LOCK_WAIT_S) as acquired:
        if not acquired:
            log.warning("等锁超过 %.0f 秒,本轮顺延(退出码 4)", LOCK_WAIT_S)
            return exitcodes.LOCK

        conn = db.connect(paths.DB_PATH)
        db.init_schema(conn)

        # 持有锁时不可能有别的轮次在跑:没有结束时间的旧记录是被中断的进程留下的,标成失败
        for stale_id in repo.close_abandoned_runs(conn, exitcodes.ALERT):
            log.warning("轮次 %s 没有正常结束(进程被中断),已记为失败", stale_id)

        watchdog_note = _check_watchdog_heartbeat(conn)

        # 定时槽位幂等(FR-02):每槽每天只算一次,已完成直接跳过。
        # 槽位归属日不一定是今天:机器睡过了昨天的槽位,任务计划会在醒来后补跑(StartWhenAvailable),
        # 那一轮属于昨天——记到今天会让今天真正的槽位被当成已完成而跳过(2026-12-14 实测)
        slot_day = _slot_day(config, slot, clock.now()) if slot else None
        if trigger == "scheduled" and slot and repo.slot_done(conn, slot_day, slot):
            log.info("槽位 %s(%s)已完成,跳过本轮", slot, slot_day)
            conn.close()
            return exitcodes.OK

        from . import __version__
        run_id = repo.start_run(conn, trigger=trigger, slot=slot, version=__version__)
        _current_run_id = run_id
        log.info("==== 一轮开始 run_id=%s trigger=%s slot=%s 版本=%s ====", run_id, trigger, slot, __version__)

        # 词库(FR-07:手动轮 --kw 临时词覆盖)
        include = kw if kw else config.include
        matcher = KeywordMatcher(include, config.batch_penetrate, config.exclude)

        # 首轮基线(FR-35)按站点判断:见 _run_site 里的 baseline.is_first_run_for
        # 临时词库的手动轮(--kw):不读也不写负缓存,否则用临时词判出的「未命中」会压掉正式词库本该命中的公告
        transient_vocab = bool(kw)

        # 站点集合:config 启用站;--site 手动强制单站(FR-07,忽略 enabled=false)
        if site:
            sc = config.sites.get(site)
            if sc is None:
                log.error("未知站点代号: %s", site)
                repo.finish_run(conn, run_id, exitcodes.ALERT, sites_summary={"error": f"未知站点 {site}"})
                conn.close()
                return exitcodes.ALERT
            targets = [replace(sc, enabled=True)]
            log.info("[手动单站] %s(config 中 enabled=false 也强制执行)", site)
        else:
            targets = config.enabled_sites()

        outcomes: list[SiteOutcome] = []
        codes: list[int] = []
        for sc in targets:
            # FR-42 增量停止:适配器可经 ctx 询问"已扫描见过"的条目(scan_seen 表)
            stops: list[str] = []   # 适配器回报的翻页停止原因(FR-16、DATA-03)
            site_ctx = {
                "scan_new": lambda items, _s=sc.key: repo.scan_seen_new_count(conn, _s, items),
                "scan_add": lambda items, _s=sc.key: repo.scan_seen_add(conn, _s, items),
                "pen_words": list(matcher.batch_penetrate),   # ego 桥等需要在采集端判断穿透词的适配器用
                "note_stop": stops.append,
                "transient_vocab": transient_vocab,
            }
            outcome = _run_site(conn, sc, matcher, config, from_date,
                                ctx=site_ctx, run_id=run_id, stops=stops)
            outcomes.append(outcome)
            if outcome.alerting():
                codes.append(exitcodes.ALERT)
            log.info("[站点] %s: status=%s 扫=%s 命中=%s 新=%s 噪音=%s 过期=%s 已见=%s 负缓存=%s 详情失败=%s 截止变更=%s",
                     sc.key, outcome.status, outcome.scanned, outcome.matched, outcome.new,
                     outcome.skipped_noise, outcome.skipped_span, outcome.skipped_seen,
                     outcome.skipped_negcache, outcome.detail_fail, outcome.deadline_changes)

        overall = exitcodes.worst(*codes) if codes else exitcodes.OK

        # 通知阶段(FR-29/30/31,设计稿 §8):notify_enabled=false 时为灰度只记录不发信
        mail_status = None
        today = clock.now().strftime("%Y-%m-%d")
        if config.notify_enabled:
            from .notify.desktop import notify as desktop_notify
            from .notify.digest import build_daily_report
            from .notify.mailer import Mailer
            from .notify.spool import write_spool
            mailer = Mailer(config, conn)
            # 站点告警与恢复(设计稿 §9.1、Q-07):先于日报/新标汇总发送,发送成功才记告警状态
            for subject, html_part, text_part, site_key, kind in _site_alert_mails(conn, config):
                if mailer.send_notice_mail(subject, html_part, text_part):
                    if kind == "alert":
                        repo.health_mark_alerted(conn, site_key)
                    else:
                        repo.health_clear_alert(conn, site_key)
                    log.info("站点%s通知已送达: %s", "告警" if kind == "alert" else "恢复", subject)
                else:
                    log.warning("站点通知发送失败,下一轮重新判定: %s", subject)
            extra_html = extra_text = ""
            report_due = repo.kv_get(conn, "last_report_date") != today
            if report_due:
                extra_html, extra_text = build_daily_report(conn, today)
            elif watchdog_note:
                extra_html = f"<p style='color:#b00'>⚠ {watchdog_note}</p>"
                extra_text = f"⚠ {watchdog_note}"
            mail_status, dual_fail, channel_results = mailer.send_pending(
                extra_html=extra_html, extra_text=extra_text,
                subject_suffix=" + 日报" if report_due else "")
            # 日报经主通道或备援送出都算已发,否则 SMTP 故障期间每轮重发同一份日报
            if report_due and (mail_status == "sent" or channel_results.get("_fallback_ok")):
                repo.kv_set(conn, "last_report_date", today)
            if mail_status == "sent_via_fallback":
                # 公告与日报已由备援送达;主通道坏了要让人知道,但每天只提醒一次
                log.warning("邮件主通道失败,本轮由备援通道送达")
                if repo.kv_get(conn, "toast_smtp_down_date") != today:
                    repo.kv_set(conn, "toast_smtp_down_date", today)
                    desktop_notify("bidwatch 邮件主通道失败", "本轮公告与日报已由备援通道送达;请修复 SMTP 授权码(bw mail-test 验证)")
            if dual_fail:
                write_spool(repo.get_pending(conn), channel_results)
                # 提醒每天至多一次(FR-34):连续故障时不需要每轮弹窗
                if repo.kv_get(conn, "toast_mail_fail_date") != today:
                    repo.kv_set(conn, "toast_mail_fail_date", today)
                    desktop_notify("bidwatch 邮件通道失败", "待发公告已落盘,恢复后自动补发"
                                 + (";已由备援先行送达" if channel_results.get("_fallback_ok") else ""))
                overall = exitcodes.worst(overall, exitcodes.MAIL)
            if mail_status == "no_channels":
                # RR-05/OPS-06:通知已开启却没有任何可用邮件通道——明确按故障处理,不当正常轮次
                _toast_once(conn, "no_channels",
                            "通知已开启,但没有任何可用的邮件通道(用 doctor 检查凭据与 agently 备援);公告保留待发")
                overall = exitcodes.worst(overall, exitcodes.MAIL)
            log.info("邮件阶段: %s (%s)", mail_status, channel_results)
        else:
            n_pending = len(repo.get_pending(conn))
            log.info("[灰度] notify.enabled=false,只记录不发信(待发 %d 条)", n_pending)

        baselined = [o.key for o in outcomes if o.baselined]
        if baselined:
            # FR-35:基线标记(整库标记只在第一次出现基线轮时写,供历史记录)
            if repo.kv_get(conn, "baseline_done") is None:
                repo.kv_set(conn, "baseline_done", clock.now().isoformat(timespec="seconds"))
            log.info("[基线] 本轮首次建档的站点 %s:命中 %d 条只建档不发信",
                    ", ".join(baselined), sum(o.matched for o in outcomes if o.baselined))
        if slot and overall == exitcodes.OK:
            repo.mark_slot_done(conn, slot_day, slot, run_id)
            log.info("槽位完成: %s(%s)", slot, slot_day)

        try:
            bak = backup.backup_daily(conn, paths.DB_PATH, paths.BACKUP_DIR)
            if bak:
                log.info("当日备份完成: %s", bak.name)
        except Exception as e:
            log.exception("备份失败(不影响本轮退出码)")
            _toast_once(conn, "backup_fail", f"今日数据库备份不可用:{str(e)[:160]}")
        try:
            repo.scan_seen_prune(conn, keep_days=8)   # FR-42 已扫描指纹按日滚动(覆盖 7 天回看上限)
            repo.seen_titles_prune(conn, keep_days=8)  # 词库预演素材同样按日滚动
            repo.negcache_prune(conn, keep_days=120)  # 负缓存到期后重新取正文再判
        except Exception:
            log.exception("scan_seen 清理失败")
        try:
            pruned = repo.prune_runs(conn, keep_days=400)   # DATA-23:轮次明细保留 400 天
            if pruned:
                log.info("清理 %d 天前的轮次明细 %d 条", 400, pruned)
        except Exception:
            log.exception("轮次明细清理失败")

        summary = {o.key: {"status": o.status, "scanned": o.scanned, "matched": o.matched,
                           "new": o.new, "error": o.error} for o in outcomes}
        repo.finish_run(conn, run_id, overall, new_hits=sum(o.new for o in outcomes),
                        mail_status=mail_status, sites_summary=summary)
        log.info("==== 一轮结束 exit=%s new=%s ====", overall, sum(o.new for o in outcomes))
        conn.close()
        return overall


SITE_ALERT_AFTER = 2                       # Q-07:连续 2 轮失败才告警
SITE_ALERT_INTERVAL = timedelta(hours=24)   # 同一站 24 小时至多一封
_BLOCKED_RE = re.compile(
    r"瑞数|挑战|拦截|blocked|验证页|人机|安全验证|未过防护|未通过|HTTP 403|HTTP 412|HTTP 429", re.IGNORECASE)


def classify_site_error(message: str) -> str:
    """RR-08:把采集失败分成「疑似被拦截」(blocked)与「报错」(error);真空窗(empty)由调用方单独判定。"""
    return "blocked" if _BLOCKED_RE.search(message or "") else "error"


def _site_alert_mails(conn, config: AppConfig) -> list[tuple[str, str, str, str, str]]:
    """(主题, HTML, 文本, 站点代号, alert|recover)。告警状态由调用方在发送成功后才记录。"""
    import html as _html
    out: list[tuple[str, str, str, str, str]] = []
    at = clock.now()
    for sc in config.enabled_sites():
        h = repo.health_get(conn, sc.key)
        if not h:
            continue
        name = _html.escape(sc.name)
        failing = h["consec_fail"] >= SITE_ALERT_AFTER
        alerted = h["last_alert_kind"] == "alerting"
        last_alert = None
        if h["last_alert_at"]:
            try:
                last_alert = datetime.fromisoformat(h["last_alert_at"])
            except ValueError:
                last_alert = None
        if failing and (not alerted or last_alert is None or at - last_alert >= SITE_ALERT_INTERVAL):
            latest = repo.latest_site_run(conn, sc.key)
            kind = (latest["status"] if latest else None) or "error"
            reason = _html.escape(str((latest["error"] if latest else "") or "无错误详情")[:300] or "无错误详情")
            last_ok = _html.escape(str(h["last_ok_at"] or "从未成功"))
            what = "疑似被站点的防护或验证页拦住" if kind == "blocked" else "采集报错"
            out.append((
                f"bidwatch 站点告警:{sc.name} 连续 {h['consec_fail']} 轮失败({kind})",
                f"<h2>站点告警</h2><p><b>{name}</b> 已连续 {h['consec_fail']} 轮采集失败,"
                f"最近一次属于「{what}」。</p><p>最近成功:{last_ok}</p>"
                f"<p style='color:#b00'>{reason}</p>"
                "<p>其余站点不受影响;恢复后会再发一封恢复通知。此告警同一站点 24 小时至多一封。</p>",
                f"站点告警:{sc.name} 已连续 {h['consec_fail']} 轮采集失败({what})\n最近成功: {last_ok}\n原因: {reason}\n",
                sc.key, "alert"))
        elif alerted and h["consec_fail"] == 0:
            last_ok = _html.escape(str(h["last_ok_at"]))
            out.append((
                f"bidwatch 站点恢复:{sc.name}",
                f"<p><b>{name}</b> 已恢复采集(最近成功 {last_ok})。</p>",
                f"站点恢复:{sc.name} 已恢复采集(最近成功 {last_ok})",
                sc.key, "recover"))
    return out


_DT_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def _same_instant(a: str, b: str) -> bool:
    """两个时间字符串是否同一时刻(能解析就按时刻比,解析不了按原文比)。"""
    def parse(v):
        for fmt in _DT_FORMATS:
            try:
                return datetime.strptime((v or "").strip(), fmt)
            except ValueError:
                continue
        return None
    pa, pb = parse(a), parse(b)
    if pa is not None and pb is not None:
        return pa == pb
    return (a or "").strip() == (b or "").strip()


def _track_deadline_change(conn, key: str, item: NoticeItem) -> bool:
    """已入库公告的截止时间跟踪(FR-28、DATA-06/11)。

    只在新值非空且与库里不同的时候动作——适配器偶尔取不到截止时间(新值为空)不算变化,
    否则一次详情抓取失败就会把已通知的公告打回待发。已通知的回到待发并标注「截止变更」;
    待发、灰度、基线里的只更新截止时间。返回是否触发了一次重新通知。
    """
    if not item.deadline:
        return False
    old = repo.notice_deadline(conn, key)
    if old and _same_instant(old, item.deadline):
        return False
    status = repo.notice_status(conn, key)
    if status == "notified":
        repo.requeue_for_deadline_change(conn, key, item.deadline)
        log.info("[截止变更] %s:%s → %s,回到待发", item.title[:40], old or "无", item.deadline)
        return True
    repo.update_deadline(conn, key, item.deadline)
    return False


def _toast(body: str, title: str = "bidwatch") -> None:
    """桌面提醒,绝不抛异常。"""
    try:
        from .notify.desktop import notify as desktop_notify
        desktop_notify(title, body)
    except Exception:
        log.exception("桌面通知失败")


def _toast_once(conn, key: str, body: str, title: str = "bidwatch") -> None:
    """同类提醒每天至多一次(FR-34)。"""
    today = clock.now().strftime("%Y-%m-%d")
    if repo.kv_get(conn, f"toast_{key}_date") == today:
        return
    repo.kv_set(conn, f"toast_{key}_date", today)
    _toast(body, title)


def _check_watchdog_heartbeat(conn) -> str | None:
    """看门狗超过 HEARTBEAT_MAX_AGE 没运行 → 桌面提醒(每日至多一次)并返回一句说明(随邮件带出)。"""
    from . import watchdog
    try:
        if watchdog.heartbeat_is_fresh():
            return None
        age = watchdog.heartbeat_age()
        if age is None:
            text = "看门狗从未运行"
        else:
            minutes = int(age.total_seconds() // 60)
            span = f"{minutes} 分钟" if minutes < 90 else f"{minutes / 60:.1f} 小时"
            text = f"看门狗已 {span} 没有运行"
        text += "(它应每小时触发一次;用 doctor 检查计划任务 ebid-watchdog)"
    except Exception:
        log.exception("看门狗心跳检查失败")
        return None
    log.warning("[看门狗心跳] %s", text)
    today = clock.now().strftime("%Y-%m-%d")
    if repo.kv_get(conn, "watchdog_stale_alert_date") == today:
        return None   # 当日已提醒过:桌面通知与邮件都只发一次,不逐轮重复(FR-34)
    try:
        from .notify.desktop import notify as desktop_notify
        desktop_notify("bidwatch 看门狗未运行", text)
    except Exception:
        log.exception("桌面通知失败")
    repo.kv_set(conn, "watchdog_stale_alert_date", today)
    return text


DETAIL_ITEM_TIMEOUT_S = 60     # 单条公告的正文抓取超时(国网、华电每条都可能新起一个浏览器)
DETAIL_BUDGET_S = 240        # 每站每轮用于正文抓取的总预算;超出的条目留到下一轮(FR-22 本来就会重试)


def _vocab_fingerprint(include: list[str]) -> str:
    """核心词库的指纹,写进负缓存:词库一变,旧的「未命中」记录自动失效。"""
    return hashlib.sha1("|".join(sorted(include)).encode("utf-8")).hexdigest()[:12]


def _run_site(conn, sc: SiteConfig, matcher: KeywordMatcher, config: AppConfig,
              from_date: str | None, ctx: dict | None = None,
              run_id: str | None = None, stops: list[str] | None = None) -> SiteOutcome:
    out = SiteOutcome(key=sc.key)
    try:
        adapter_cls = registry.get_adapter(sc.key)
    except registry.SiteNotImplemented as e:
        out.status, out.error = classify_site_error(str(e)), str(e)
        _write_site_run(conn, run_id, None, out)
        return out

    adapter = adapter_cls(_adapter_config(sc, config))
    # ego 类适配器逐词查询用当前词库(手动 --kw 已反映在 matcher.include,FR-07)
    if hasattr(adapter, "keywords") and not getattr(adapter, "keywords", None):
        adapter.keywords = list(matcher.include[:10])
    meta = adapter.meta
    # 首轮基线按站点判断(FR-35):要在本站的健康状态被刷新之前算
    first_run = baseline.is_first_run_for(conn, sc.key)
    out.baselined = first_run and not sc.gray
    transient_vocab = bool((ctx or {}).get("transient_vocab"))
    vocab_hash = _vocab_fingerprint(matcher.include)

    # 窗口(§7.1):--from 覆盖起点(FR-07);否则按 last_ok_at 规则
    if from_date:
        start = datetime.fromisoformat(from_date)
        now = clock.now()
        window = windows.Window(start=start, end=now, max_pages=windows.ABS_MAX_PAGES,
                                missed_days=(now - start).days, deep_paging=True, is_catchup=True)
    else:
        health = repo.health_get(conn, sc.key)
        last_ok = None
        if health and health["last_ok_at"]:
            try:
                last_ok = datetime.fromisoformat(health["last_ok_at"])
            except ValueError:
                last_ok = None
        window = windows.compute_window(last_ok, supports_time_query=meta.supports_time_query)
    log.info("[%s] %s", sc.key, window.reason_text)

    # 采集
    items: list[NoticeItem] = []
    try:
        async def _collect():
            async def _gen():
                async for it in adapter.scrape_list(ctx=ctx, window=window):
                    yield it
            return [it async for it in _gen()]
        # FR-14:分站超时——某个站卡住只跳过该站,不拖垮整轮(同步阻塞的请求要等当前这一次返回后才会被打断)
        items = asyncio.run(asyncio.wait_for(_collect(), timeout=max(5, int(meta.timeout_s))))
    except (asyncio.TimeoutError, TimeoutError):
        out.status, out.error = "error", f"超时:采集超过 {meta.timeout_s} 秒仍未结束,已跳过该站(FR-14)"
        log.error("[%s] %s", sc.key, out.error)
        _write_site_run(conn, run_id, window, out)
        repo.health_update(conn, sc.key, ok=False, status="error")
        return out
    except Exception as e:
        out.status, out.error = classify_site_error(f"{type(e).__name__}: {e}"), f"{type(e).__name__}: {e}"
        log.exception("[%s] 采集异常", sc.key)
        _write_site_run(conn, run_id, window, out)
        repo.health_update(conn, sc.key, ok=False, status="error")
        return out

    out.scanned = len(items)
    out.pages = window.max_pages if items else 0

    out.stop_reasons = sorted(set(stops or []))
    if not items:
        failed = [r for r in out.stop_reasons if "请求失败" in r]
        if failed:
            # 一条都没取到,原因是请求失败:这不是真空窗(RR-08),按失败计
            out.status = "error"
            out.error = "取数失败: " + "; ".join(failed)[:200]
        elif getattr(meta, "min_rows", 0) > 0:
            # 请求都「成功」却一条都解析不到,而该站正常时不少于 min_rows 条:
            # 多半是页面改版或被拦截,不是真空窗(RR-08)
            out.status = "error"
            out.error = (f"结构校验失败:取到 0 条,而该站正常时不少于 {meta.min_rows} 条"
                         "(疑似页面改版或被拦截;用 selftest --site 核对)")
        else:
            out.status = "empty"   # 真空窗;blocked/error 才算失败(§9.1)
        _write_site_run(conn, run_id, window, out)
        repo.health_update(conn, sc.key, ok=(out.status == "empty"), status=out.status)
        return out

    now_dt = clock.now()
    span_cutoff = now_dt - timedelta(days=config.pub_date_span_days)
    detail_deadline = time.monotonic() + DETAIL_BUDGET_S   # 正文抓取预算从此刻起算
    oldest_pub = None   # 本轮取到的最旧发布日期(过滤之前的全部条目),用于判断页数上限是否切掉了窗口
    scanned_rows: list[tuple[str, str, str, str | None, str | None]] = []   # (标题, 站内标识, 链接, 发布日期, 通道),含未命中
    for item in items:
        if item.pub_date:
            try:
                d = datetime.fromisoformat(item.pub_date[:10]).date()
                oldest_pub = d if oldest_pub is None or d < oldest_pub else oldest_pub
            except ValueError:
                pass
        # 内容安全(NFR-16、NFR-17,红线):公告内容一律视为不可信数据——
        # 标题去控制字符并限长;链接按站点白名单校验,不合格的回退为该站入口页;正文去控制字符并限长
        item.title = safety.clean_text(item.title)
        if not item.title:
            continue
        if not safety.url_allowed(item.url, meta.base_url, getattr(meta, "extra_hosts", ())):
            log.warning("[%s] 链接不在站点白名单内,已回退为入口页: %.80s", sc.key, item.url)
            item.url = meta.base_url
        if item.content:
            item.content = safety.clean_block(item.content, MAX_CONTENT_CHARS)
        scanned_rows.append((item.title, item.native_id or item.url, item.url, item.pub_date, item.channel))
        # 噪音过滤
        if classify.is_notice_noise(item.title, item.url):
            out.skipped_noise += 1
            continue
        # 跨度过滤(FR-12):无日期放行
        if item.pub_date:
            try:
                if datetime.fromisoformat(item.pub_date[:10]) < span_cutoff:
                    out.skipped_span += 1
                    continue
            except ValueError:
                pass
        key = item.dedup_key()
        if repo.notice_exists(conn, key):
            if _track_deadline_change(conn, key, item):   # FR-28/DATA-11:同一公告截止时间变了要重新通知
                out.deadline_changes += 1
            out.skipped_seen += 1
            continue

        # 匹配(FR-20:站内搜索来源直接放行)
        result = matcher.classify_title(item.title)
        if item.search_hit and not result.matched and not result.excluded_by:
            # FR-20:站内搜索来源放行(标题可能被截断);FR-17 优先——排除词命中仍然丢弃
            result = MatchResult(matched=True, matched_by="搜索命中")
        if result.excluded_by:
            continue   # 排除词:丢弃(RR-06 原因已在 matched_by 语义外,计数可加)
        if result.need_penetration:
            trigger_word = result.penetrate_trigger
            # 站点没有可读正文时(国网),「正文里没有核心词」其实只是「标题与元信息里没有」——
            # 按宁重勿漏放行并标注,不进负缓存(G-01);可以用 keywords.notify_when_body_unreadable 关掉
            admit_unreadable = (getattr(meta, "body_access", "full") == "metadata"
                                and config.notify_when_body_unreadable)

            def unreadable_admission() -> MatchResult:
                log.info("[正文未获取] %s:站点没有可读正文,按「宁重勿漏」放行", item.title[:40])
                return MatchResult(matched=True, matched_by=f"{trigger_word}|正文未获取")

            if item.content:
                # 适配器已富化正文(华电/国网详情富化):直接判定,无重复抓取成本
                result = matcher.match_with_content(item.title, item.content)
                if not result.matched:
                    if not admit_unreadable:
                        continue
                    result = unreadable_admission()
            else:
                # 批次穿透(FR-19);负缓存只记「成功取回且未命中」(FR-21/RR-06)。
                # 临时词库的手动轮不读不写负缓存;正式轮按词库指纹比对,词库变了旧记录失效
                use_negcache = item.native_id and not transient_vocab
                if use_negcache and repo.negcache_has(conn, item.site, item.native_id, vocab_hash):
                    out.skipped_negcache += 1
                    continue
                if time.monotonic() > detail_deadline:
                    out.detail_fail += 1   # 本站正文抓取预算用完:不缓存,留到下一轮
                    continue
                detail = None
                try:
                    detail = asyncio.run(asyncio.wait_for(
                        adapter.scrape_detail(ctx=None, url=item.url), timeout=DETAIL_ITEM_TIMEOUT_S))
                except (asyncio.TimeoutError, TimeoutError):
                    log.warning("[%s] 详情抓取超时(%s)", sc.key, item.title[:30])
                except Exception as e:
                    log.warning("[%s] 详情异常(%s): %s", sc.key, item.title[:30], e)
                if not detail:
                    out.detail_fail += 1   # FR-22:不保存不进负缓存,下一轮重试
                    continue
                result = matcher.match_with_content(item.title, detail)
                if not result.matched:
                    if admit_unreadable:
                        result = unreadable_admission()
                    else:
                        if use_negcache:
                            repo.negcache_add(conn, item.site, item.native_id, "正文已取未命中", vocab_hash)
                        out.skipped_negcache += 1
                        continue
                item.content = detail[:MAX_CONTENT_CHARS]
        if not result.matched:
            continue

        out.matched += 1
        if sc.gray:
            # 灰度站只记录不发信;转正后新命中才进待发队列(已记录的不补发)。对灰度站来说这本身就等于基线
            status = "gray"
        elif first_run:
            status = "baselined"
        else:
            status = "pending"
        repo.save_notice(
            conn, site=item.site, notice_type=item.notice_type, native_id=item.native_id,
            title=item.title, url=item.url, pub_date=item.pub_date, deadline=item.deadline,
            purchaser=item.purchaser, search_hit=int(item.search_hit),
            matched_by=result.matched_by, status=status, content=item.content,
            project_no=safety.clean_text(item.project_no, 60) if item.project_no else None,
            channel=safety.clean_text(item.channel, 30) if item.channel else None,
        )
        out.new += 1

    out.status = "ok"
    failed = [r for r in out.stop_reasons if "请求失败" in r]
    limited = [r for r in out.stop_reasons if "页数上限" in r]
    if failed:
        # 部分类目没取到:可能漏采,日报里带 ⚠(FR-16)
        out.status = "partial"
        out.error = "部分类目取数失败: " + "; ".join(failed)[:200]
    elif limited and _limit_cuts_window(oldest_pub, window):
        # 到了页数上限,而已取到的最旧一条仍晚于窗口起点:窗口内更早的公告没被翻到(FR-16)
        out.status = "partial"
        out.error = "到达页数上限且可能漏采(最旧一条 {} 仍晚于窗口起点 {}): {}".format(
            oldest_pub, window.start.date(), "; ".join(limited)[:160])
    try:
        repo.seen_titles_record(conn, sc.key, scanned_rows)   # 词库预演的素材:本轮扫到的全部标题
    except Exception:
        log.exception("seen_titles 写入失败(只影响 vocab 预演)")
    _write_site_run(conn, run_id, window, out)
    # partial 不推进「最近成功时间」:窗口没被翻完的那一段,下一轮仍要从旧水位起算接着补
    repo.health_update(conn, sc.key, ok=True, status=out.status,
                     advance=(out.status in ("ok", "empty")))
    return out


def _limit_cuts_window(oldest_pub, window) -> bool:
    """页数上限是否真的切掉了窗口内的公告。已取到的最旧公告不晚于窗口起点 → 窗口已覆盖,不算。"""
    if oldest_pub is None:
        return True   # 取到的公告都没有日期:无法证明窗口已覆盖,保守按可能漏采处理
    try:
        return oldest_pub > window.start.date()
    except Exception:
        return True


def _adapter_config(sc: SiteConfig, config: AppConfig) -> dict:
    """传给适配器的运行参数:手动词/常用词(ego 逐词查询)、ego 可执行与超时(§4.1)。"""
    nodes = (config.raw.get("nodes") or {})
    ego_cfg = nodes.get("ego") or {}
    return {
        "keywords": None,       # 由引擎在实例化后按 matcher.include 注入(见下)
        "ego_exe": ego_cfg.get("exe", "ego-browser"),
        "timeout_s": int(ego_cfg.get("timeout_s", 240)),
        "url": sc.url,
        "name": sc.name,
    }


def _write_site_run(conn, run_id, window, out: SiteOutcome) -> None:
    try:
        conn.execute(
            """INSERT OR REPLACE INTO site_runs
               (run_id, site, ok, scanned, matched, new, status, error, window_start, pages, stop_reason)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, out.key, int(out.status in ("ok", "empty")), out.scanned, out.matched, out.new,
             out.status, out.error, window.start.isoformat(timespec="seconds") if window else None,
             out.pages, "; ".join(out.stop_reasons)[:400] or None),
        )
        conn.commit()
    except Exception:
        log.exception("site_runs 写入失败")


# 说明:matched_by 记录 FR-24;detail 异常不缓存(RR-06);blocked 永不算真空窗(SITE-G7)。
