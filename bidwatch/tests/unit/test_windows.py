"""P1 时间窗测试(§7.1:7 天回看上限、24h 规则、补漏加深、FR-42 增量停止)。"""

from datetime import datetime, timedelta

from bidwatch.windows import (ABS_MAX_PAGES, DEEP_PAGES_WHEN_CATCHUP, INCREMENTAL_STOP_N,
                              PageBudget, compute_window)

NOW = datetime(2026, 12, 10, 14, 30)


def test_fresh_run_uses_24h():
    w = compute_window(None, NOW)
    assert (w.end - w.start) <= timedelta(hours=24, seconds=1)
    assert w.max_pages == 3 and not w.deep_paging


def test_last_ok_minus_1h_rule():
    last = NOW - timedelta(hours=30)
    w = compute_window(last, NOW)
    assert w.start == last - timedelta(hours=1)   # min(now-24h, last_ok-1h)
    assert w.deep_paging and w.max_pages == DEEP_PAGES_WHEN_CATCHUP


def test_lookback_capped_at_7_days():
    last = NOW - timedelta(days=90)
    w = compute_window(last, NOW)
    assert (NOW - w.start).days == 7              # max(now-7d, …) 回看上限
    assert w.max_pages <= ABS_MAX_PAGES


def test_happy_path_no_deep_paging():
    last = NOW - timedelta(hours=6)
    w = compute_window(last, NOW)
    assert w.start == NOW - timedelta(hours=24)   # min(now-24h, last_ok-1h)=now-24h
    assert not w.is_catchup


def test_page_budget_incremental_stop():
    b = PageBudget(max_pages=30)
    for _ in range(INCREMENTAL_STOP_N - 1):
        assert b.register_items(10, 10) is True   # 连续已见但未达阈值
    assert b.register_items(10, 10) is False      # 达到 N → 停
    assert "增量停止" in b.stop_reason


def test_page_budget_max_pages_and_exhaust():
    b = PageBudget(max_pages=2)
    assert b.register_page() is True
    assert b.register_page() is False and b.stop_reason == "页数上限"
    b2 = PageBudget(max_pages=99)
    b2.register_page()
    b2.exhaust()
    assert b2.stop_reason == "翻完"
