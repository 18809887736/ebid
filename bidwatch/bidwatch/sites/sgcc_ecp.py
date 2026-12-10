"""国网 ECP2.0 适配器(03 §7)。P1 实现:拦截 ecpwcmcore XHR 取列表 JSON,详情正文穿透。"""

from __future__ import annotations

from .base import SiteAdapter, SiteMeta


class SgccEcpAdapter(SiteAdapter):
    meta = SiteMeta(name="sgcc", display_name="国家电网ECP2.0",
                    base_url="https://ecp.sgcc.com.cn",
                    notice_types=["招标公告"])

    async def scrape_list(self, ctx, window):
        raise NotImplementedError("P1 实现(03 §7;批次穿透主来源)")

    async def scrape_detail(self, ctx, url):
        raise NotImplementedError("P1 实现")
