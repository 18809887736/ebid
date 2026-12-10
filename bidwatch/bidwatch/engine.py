"""一轮编排(设计稿 §3/§7)。

P0 范围:锁 → 配置 → 空轮入库(run/site_runs 摘要)→ 当日槽位 → 每日备份 → 退出码。
站点采集与匹配循环在 P1 接入(engine 内 TODO(P1) 标记处)。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from . import exitcodes, paths
from .config import AppConfig, ConfigError, load_config
from .lock import RoundLock
from .storage import backup, db, repo

log = logging.getLogger("bidwatch.engine")

LOCK_WAIT_S = 300.0  # 设计稿 §3.2:拿不到锁最多等 5 分钟,超时退出码 4


def run_round(cfg_path: Path | None = None, *, trigger: str = "manual", slot: str | None = None,
              site: str | None = None, kw: list[str] | None = None, from_date: str | None = None,
              config: AppConfig | None = None) -> int:
    """执行一轮,返回退出码(FR-40)。参数 cfg_path/config 二选一;site/kw/from_date 为手动轮选项(FR-07)。"""
    logsetup_logger = logging.getLogger("bidwatch")
    paths.ensure_runtime_dirs()

    if config is None:
        try:
            config = load_config(cfg_path or paths.CONFIG_PATH)
        except ConfigError as e:
            logsetup_logger.error("[配置错误] %s", e)
            return exitcodes.ALERT

    lock = RoundLock(paths.LOCK_PATH)
    with lock.acquire(wait_s=LOCK_WAIT_S) as acquired:
        if not acquired:
            log.warning("等锁超过 %.0f 秒,本轮顺延(退出码 4)", LOCK_WAIT_S)
            return exitcodes.LOCK

        conn = db.connect(paths.DB_PATH)
        db.init_schema(conn)

        # 定时槽位幂等(FR-02):每槽每天只算一次,已完成直接跳过
        if trigger == "scheduled" and slot and repo.slot_done(conn, datetime.now().strftime("%Y-%m-%d"), slot):
            log.info("槽位 %s 当日已完成,跳过本轮", slot)
            conn.close()
            return exitcodes.OK

        version = _version()
        run_id = repo.start_run(conn, trigger=trigger, slot=slot, version=version)
        log.info("==== 一轮开始 run_id=%s trigger=%s slot=%s 版本=%s ====", run_id, trigger, slot, version)

        code = exitcodes.OK
        new_hits = 0
        sites_summary: dict = {}

        # TODO(P1): 站点采集循环(设计稿 §5 适配器 / §7 窗口与匹配 / classify 页分类)。
        #   for sc in config.enabled_sites(): 逐站采集 → site_runs/health 写入 → 匹配入库。
        #   P0 阶段所有站点 enabled=false,此处为空轮。
        enabled = config.enabled_sites()
        sites_summary["enabled"] = [s.key for s in enabled]
        sites_summary["note"] = "P0 骨架:采集循环未接入(见设计稿 §17 分期)"
        if enabled:
            log.info("[P0] 检测到 %d 个启用站点,但采集循环属 P1 范围,本轮未采集", len(enabled))

        # 当日槽位(FR-02):仅定时轮在成功后记完成
        if slot and code == exitcodes.OK:
            repo.mark_slot_done(conn, datetime.now().strftime("%Y-%m-%d"), slot, run_id)
            log.info("槽位完成: %s", slot)

        # 每日备份(DATA-21)
        try:
            bak = backup.backup_daily(conn, paths.DB_PATH, paths.BACKUP_DIR)
            if bak:
                log.info("当日备份完成: %s", bak.name)
        except Exception:
            log.exception("备份失败(不影响本轮退出码,看门狗会提示)")

        repo.finish_run(conn, run_id, code, new_hits=new_hits, mail_status=None,
                        sites_summary=sites_summary)
        log.info("==== 一轮结束 exit=%s new=%s ====", code, new_hits)
        conn.close()
        return code


def _version() -> str:
    from . import __version__
    return __version__
