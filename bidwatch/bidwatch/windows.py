"""采集时间窗(FR-05/FR-16/FR-42,设计稿 §7.1,规则沿用 V2 定案)。

- 窗口起点 = max(now−7d 回看上限, min(now−24h, last_ok_at−1h));last_ok_at 仅在翻页穷尽时由引擎前移。
- 页数上限:每 24h 约 5 页折算,绝对上限 30;漏跑加深:无时间查询的站,窗口跨度>24h 时翻页上限提至 10 页。
- FR-42 增量停止:连续 N 条已见过即停(建议 N=10),与翻完/页上限并列,停止原因记录在案。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

MAX_LOOKBACK_DAYS = 7
PAGES_PER_DAY = 5
ABS_MAX_PAGES = 30
DEEP_PAGES_WHEN_CATCHUP = 10
INCREMENTAL_STOP_N = 10


@dataclass(frozen=True)
class Window:
    start: datetime                  # 窗口起点(含)
    end: datetime                    # now(含)
    max_pages: int
    missed_days: int                 # >0 表示需要加深翻页的补漏窗口
    deep_paging: bool                # 无时间查询的站是否应加深翻页
    is_catchup: bool                 # 与常规 24h 相比是否在补漏

    @property
    def reason_text(self) -> str:
        span = (self.end - self.start).total_seconds() / 86400
        return f"窗口 {self.start:%Y-%m-%d %H:%M}~{self.end:%Y-%m-%d %H:%M}({span:.1f} 天, 页上限 {self.max_pages})"


def compute_window(last_ok_at: datetime | None, now: datetime | None = None,
                   supports_time_query: bool = False) -> Window:
    """按 §7.1 规则计算窗口。supports_time_query=False 时窗口仅用于决定翻页深度。"""
    now = now or datetime.now()
    catchup_start = min(now - timedelta(hours=24), (last_ok_at - timedelta(hours=1)) if last_ok_at else now - timedelta(hours=24))
    start = max(now - timedelta(days=MAX_LOOKBACK_DAYS), catchup_start)
    # 超过一天窗口且留 1h 余量才算补漏(恰好 24h 是常规窗,不算漏跑)
    span = now - start
    is_catchup = span > timedelta(hours=25)
    missed_days = max(0, int(span.total_seconds() // 86400)) if is_catchup else 0
    if supports_time_query:
        max_pages = min(ABS_MAX_PAGES, max(PAGES_PER_DAY, missed_days * PAGES_PER_DAY + PAGES_PER_DAY))
    else:
        # 无时间查询:默认列表页;漏跑日加深翻页(DEEP_PAGES_WHEN_CATCHUP),常规只取前几页
        max_pages = DEEP_PAGES_WHEN_CATCHUP if is_catchup else 3
    return Window(start=start, end=now, max_pages=max_pages,
                  missed_days=missed_days, deep_paging=not supports_time_query and is_catchup,
                  is_catchup=is_catchup)


def advance_last_ok(last_ok_at: datetime | None, now: datetime | None = None) -> datetime:
    """翻页穷尽且未撞上限时前移水位(设计稿 §7.1);由引擎在站点全成功后调用。"""
    return now or datetime.now()


@dataclass
class PageBudget:
    """翻页预算与停止原因(FR-16/FR-42)。"""

    max_pages: int
    stop_reason: str | None = None
    pages_seen: int = 0
    _consecutive_seen: int = 0

    def register_page(self) -> bool:
        """登记一页;返回是否允许继续。"""
        self.pages_seen += 1
        if self.pages_seen >= self.max_pages:
            self.stop_reason = "页数上限"
            return False
        return True

    def register_items(self, seen_before_count: int, seen_after_count: int) -> bool:
        """登记一页的结果;连续 INCREMENTAL_STOP_N 条已见过即停(FR-42)。"""
        new_items = max(0, seen_after_count - seen_before_count)
        if new_items == 0:
            self._consecutive_seen += 1
            if self._consecutive_seen >= INCREMENTAL_STOP_N:
                self.stop_reason = f"增量停止(连续 {INCREMENTAL_STOP_N} 条已见)"
                return False
        else:
            self._consecutive_seen = 0
        return True

    def exhaust(self) -> None:
        self.stop_reason = "翻完"
