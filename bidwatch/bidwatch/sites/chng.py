"""华能集团电子商务平台(W08)。2026-12-11 实测:

- 本机无头浏览器过不了它的防护(32 秒仍是空白页,接口 400);ego 真实浏览器约 4 秒加载出来,列表接口公开可用
  → node=ego(与 cdt_portal 同一节点,桥任务 `chng`)。
- 列表接口 POST /scm-uiaoauth-web/s/business/uiaouth/queryAnnouncementByTitle {type:"103", start, limit:20}
  (103=招标公告);返回 totalCount 与 root[],每行自带 announcementHtml(正文),批次穿透不需要另取详情。
- 试过的关键词参数(title/announcementTitle/keyword)都被忽略;发布量约 20~25 条/天,按页扫描 + FR-42 即可。
- 截止时间:列表无专门字段,从正文里取「投标/递交/报价截止时间」(DATA-25 尽力输出)。
- 详情页:/channel/home/#/detail?id={announcementId}(参考实现给出的口径)。
"""

from __future__ import annotations

import logging
import re
from typing import AsyncIterator

from ..nodes import ego
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date, norm_time
from .registry import register

log = logging.getLogger("bidwatch.sites.chng")

_BASE = "https://ec.chng.com.cn"
_PAGE_SIZE = 20
_RE_DEADLINE = re.compile(
    r"(递交截止时间|投标截止时间|报价截止时间|申请响应截止时间|响应文件递交截止时间|提交截止时间)"
    r"[：:]?\s*([0-9]{4}[-年][0-9]{1,2}[-月][0-9]{1,2}日?[ ]?[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)"
)


def parse_ego_rows(text: str) -> list[dict]:
    """桥返回的行(列表 JSON)→ 有效公告行;标题或 id 缺失的丢弃(供标定共用)。"""
    import json
    try:
        rows = json.loads(text) if isinstance(text, str) else text
    except (json.JSONDecodeError, ValueError):
        return []
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        title = str(r.get("announcementTitle") or "").strip()
        rid = str(r.get("announcementId") or "")
        if title and rid:
            out.append(r)
    return out


def detail_deadline(text: str | None) -> str | None:
    if not text:
        return None
    m = _RE_DEADLINE.search(text)
    return m.group(2) if m else None


@register
class ChngAdapter(SiteAdapter):
    meta = SiteMeta(name="chng", display_name="华能集团电商",
                    base_url=_BASE, node="ego",
                    notice_types=["招标公告"],
                    timeout_s=300,
                    min_rows=10)   # 单页 20 条

    def __init__(self, config: dict | None = None):
        self.ego_exe: str = (config or {}).get("ego_exe") or "ego-browser"
        self.timeout_s: int = int((config or {}).get("timeout_s", 240))

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        import asyncio
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        max_pages = max(1, min(int(window.max_pages), 8))
        pen_words = list((ctx or {}).get("pen_words") or [])
        result = await asyncio.to_thread(ego.run_task, "chng", [], exe=self.ego_exe,
                                         timeout_s=self.timeout_s, pages=max_pages,
                                         extra={"pen": pen_words, "max_detail": 15})
        if not result.ok:
            raise RuntimeError(f"ego 桥(华能)失败: {result.error}")
        by_page: dict[int, list[dict]] = {}
        for row in parse_ego_rows(result.rows):
            by_page.setdefault(int(row.get("_page") or 1), []).append(row)
        stop = StopNote(ctx, "招标公告")
        last_full = False
        for page_no in sorted(by_page):
            rows = by_page[page_no]
            last_full = len(rows) >= _PAGE_SIZE
            items = []
            for row in rows:
                rid = str(row.get("announcementId"))
                title = str(row.get("announcementTitle") or "").strip()
                text = row.get("text") or None
                items.append(NoticeItem(
                    site=self.meta.name, notice_type="招标公告",
                    native_id=rid, title=title,
                    url=f"{_BASE}/channel/home/#/detail?id={rid}",
                    pub_date=norm_date(row.get("createtime")),
                    deadline=norm_time(detail_deadline(text)),
                    purchaser=(str(row.get("companyName") or "").strip()) or None,
                    project_no=(str(row.get("businessInfo") or row.get("tenderNo") or "").strip()) or None,
                    channel="接口列表",
                    content=text,
                ))
            log.info("招标公告 第 %d 页: %d 条", page_no, len(items))
            fully_seen = False
            pairs = [(it.title, it.url) for it in items]
            if scan_new and pairs:
                new = scan_new(pairs)
                if scan_add:
                    scan_add(pairs)
                fully_seen = (new == 0)
            for it in items:   # 整页已见的那一页也照常产出,扫描量如实上报(与其它适配器一致)
                yield it
            if fully_seen:
                log.info("增量停止: 第 %d 页整页已见", page_no)
                stop.set("增量停止")
                break
            if len(rows) < _PAGE_SIZE:
                stop.set("翻完")   # 桥脚本在不满一页时就停了
        stop.finish(last_full, max_pages)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        return None   # 正文已随列表富化(content);独立详情页不在 ego 桥的采集范围内
