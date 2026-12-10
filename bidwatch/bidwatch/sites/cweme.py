"""犀维(cweme)适配器(03 §4)。P1 实现:GET 列表页拿会话 → 页内 POST indexController/getList;备选接口 pendingGxnotice/selectall 实测择优(U5)。"""

from __future__ import annotations

from .base import SiteAdapter, SiteMeta


class CwemeAdapter(SiteAdapter):
    meta = SiteMeta(name="cweme", display_name="大唐集团电商(犀维)",
                    base_url="https://www.cweme.cn",
                    notice_types=["招标公告", "非招标公告", "变更公告"])

    async def scrape_list(self, ctx, window):
        raise NotImplementedError("P1 实现(03 §4;接口字段含 deadline,对齐 DATA-25)")

    async def scrape_detail(self, ctx, url):
        raise NotImplementedError("P1 实现")
