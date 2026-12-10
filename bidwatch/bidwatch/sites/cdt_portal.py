"""大唐 cdt-ec 门户适配器(03 §5,node=ego)。

通道:ego-browser 真实浏览器过瑞数后页内 POST getList(2026-10-30 实测;桥协议见 nodes/ego_bridge.mjs)。
逐词查询产生 search_hit 条目(FR-20:搜索来源放行,标题截断也收录);门户独有公告(如阳城 AVC 案例)由此覆盖。
真站冒烟属 U1(设计稿 §16),完成前保持 enabled=false。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import AsyncIterator

from ..nodes import ego
from .base import NoticeItem, SiteAdapter, SiteMeta
from .registry import register

log = logging.getLogger("bidwatch.sites.cdt_portal")

_BASE = "https://www.cdt-ec.com"


def _norm_time(v) -> str | None:
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(v / 1000).isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).isoformat(timespec="seconds")
        except ValueError:
            continue
    return s or None


@register
class CdtPortalAdapter(SiteAdapter):
    meta = SiteMeta(name="cdt_portal", display_name="大唐cdt-ec门户",
                    base_url=_BASE, node="ego",
                    notice_types=["招标公告"])

    def __init__(self, config: dict | None = None):
        self.keywords: list[str] = list((config or {}).get("keywords") or [])
        self.ego_exe: str = (config or {}).get("ego_exe") or "ego-browser"
        self.timeout_s: int = int((config or {}).get("timeout_s", 240))
        self.search_hit_if_kw_empty: bool = True

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        if not self.keywords:
            log.warning("ego 桥需要逐词查询,本轮无关键词(SITE-05:门户无全量列表页翻页通道)")
            return
        result = await _run_bridge(self.keywords, self.ego_exe, self.timeout_s)
        if not result.ok:
            raise RuntimeError(f"ego 桥失败: {result.error}")
        for row in result.rows:
            title = (row.get("message_title") or "").strip()
            notice_id = str(row.get("id") or row.get("notice_id") or "")
            if not title:
                continue
            yield NoticeItem(
                site=self.meta.name, notice_type="招标公告",
                native_id=notice_id or None, title=title,
                url=f"{_BASE}/notice/moreController/toMore?globleType=0",   # 门户无稳定详情直链,入口页 + native_id 去重
                pub_date=(_norm_time(row.get("publish_time")) or "")[:10] or None,
                deadline=_norm_time(row.get("deadline")),
                search_hit=True,   # FR-20:来自站内关键词搜索,放行
                purchaser=(row.get("purchase_unit") or "").strip() or None,
                content=None,
            )

    async def scrape_detail(self, ctx, url: str) -> str | None:
        return None   # 门户无公开直链正文;批次穿透依赖逐词查询本身


async def _run_bridge(keywords: list[str], exe: str, timeout_s: int) -> ego.EgoResult:
    import asyncio
    return await asyncio.to_thread(ego.run_task, "cdt_portal", keywords,
                                   exe=exe, timeout_s=timeout_s)
