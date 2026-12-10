"""国能E招适配器(03 §3)。P1 实现:3 类列表页翻页 + 路径日期 + 补漏加深翻页(10 页)。"""

from __future__ import annotations

from .base import SiteAdapter, SiteMeta


class ChnenergyAdapter(SiteAdapter):
    meta = SiteMeta(name="chnenergy", display_name="国能E招",
                    base_url="http://www.chnenergybidding.com.cn",
                    notice_types=["招标公告", "非招标公告", "变更公告"])

    async def scrape_list(self, ctx, window):
        raise NotImplementedError("P1 实现(03 §3 已验证通道)")

    async def scrape_detail(self, ctx, url):
        raise NotImplementedError("P1 实现")
