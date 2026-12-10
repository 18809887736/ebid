"""大唐 cdt-ec 门户适配器(03 §5,node=ego)。P1 实现:桥协议见 nodes/ego_bridge.mjs。"""

from __future__ import annotations

from .base import SiteAdapter, SiteMeta


class CdtPortalAdapter(SiteAdapter):
    meta = SiteMeta(name="cdt_portal", display_name="大唐cdt-ec门户",
                    base_url="https://www.cdt-ec.com",
                    node="ego",
                    notice_types=["招标公告"])

    async def scrape_list(self, ctx, window):
        # P1:EgoNode 子进程桥 → 逐词页内 POST getList → row 字段解析成统一契约
        raise NotImplementedError("P1 实现(03 §5;通道 2026-10-30 实测)")

    async def scrape_detail(self, ctx, url):
        raise NotImplementedError("P1 实现")
