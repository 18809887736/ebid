"""华电适配器(03 §6,复核通过的三配方 + 实现素材块)。P1 实现。"""

from __future__ import annotations

from .base import SiteAdapter, SiteMeta


class ChdtpAdapter(SiteAdapter):
    meta = SiteMeta(name="chdtp", display_name="华电集团电商",
                    base_url="https://www.chdtp.com",
                    notice_types=["招标公告", "非招标公告"])   # 变更公告无解,SITE-12 待定

    async def scrape_list(self, ctx, window):
        # P1:入口页 → 页内 POST queryWebZbgg(分页)→ toGetContent/gotoInfo 改写 /staticPage/ 直链
        #    → 同上下文新页取详情正文(批次穿透 FR-19 + 截止时间 DATA-25)
        raise NotImplementedError("P1 实现(03 §6 配方表,已真站复核)")

    async def scrape_detail(self, ctx, url):
        raise NotImplementedError("P1 实现")
