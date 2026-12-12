"""国能E招适配器(03 §3,已验证:纯 HTTP + 正则,无反爬)。

- 三类:001002 招标 / 001003 非招标 / 001004 变更;列表页 /bidweb/001/{分类}/moreinfo.html、2.html、3.html…
- 行格式:<a href="/bidweb/001/{分类}/{页码}/{yyyymmdd}/{id}.html" title="公告标题">
- native_id=URL 文件名;发布日期取路径 8 位日期;详情页直接取正文(SITE-02)。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import AsyncIterator

from . import http
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .registry import register

log = logging.getLogger("bidwatch.sites.chnenergy")

CATEGORIES = {"招标公告": "001002", "非招标公告": "001003", "变更公告": "001004"}
_ROW_RE = re.compile(
    r'<a\s+href="(?P<href>/bidweb/001/\d+/\d+/(?P<date>\d{8})/(?P<nid>[\w\-]+)\.html)"'
    r'[^>]*title="(?P<title>[^"]+)"'
)
_TAG_RE = re.compile(r"<[^>]+>")
_PAGE_SIZE = 30


def parse_rows(html: str) -> list[tuple[str, str, str, str]]:
    """(title, native_id, pub_date, href) — 供 scrape_list 与标定(selftest)共用。"""
    out = []
    for m in _ROW_RE.finditer(html or ""):
        pub = datetime.strptime(m.group("date"), "%Y%m%d").strftime("%Y-%m-%d")
        out.append((m.group("title").strip(), m.group("nid"), pub, m.group("href")))
    return out
_BASE = "http://www.chnenergybidding.com.cn"


@register
class ChnenergyAdapter(SiteAdapter):
    meta = SiteMeta(name="chnenergy", display_name="国能E招",
                    base_url=_BASE, node="http",
                    notice_types=list(CATEGORIES), min_rows=20)   # 列表页固定 30 条

    def __init__(self, config: dict | None = None):
        self.session = http.new_session()

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        for notice_type, code in CATEGORIES.items():
            pages = window.max_pages  # 无时间查询:常规 3 页,补漏日加深到 10 页
            stop = StopNote(ctx, notice_type)
            full = False
            for page_no in range(1, pages + 1):
                page_url = f"{_BASE}/bidweb/001/{code}/" + ("moreinfo.html" if page_no == 1 else f"{page_no}.html")
                try:
                    resp = http.http_get(self.session, page_url)
                    if resp.status_code != 200:
                        log.warning("%s 列表页 HTTP %s(%s)", notice_type, resp.status_code, page_url)
                        stop.set(f"请求失败(HTTP {resp.status_code})")
                        break
                except Exception as e:
                    log.warning("%s 列表页请求失败(%s): %s", notice_type, page_url, e)
                    stop.set("请求失败")
                    break
                rows = parse_rows(resp.text)
                full = len(rows) >= _PAGE_SIZE
                # FR-42 增量停止:整页均已扫描见过 → 停止翻页(站点按日期倒序,语义安全)。
                # 本页条目仍照常产出(引擎去重吸收),扫描量如实上报。
                pairs = [(t, _BASE + h) for t, _, _, h in rows]
                new = 0
                if scan_new and rows:
                    new = scan_new(pairs)
                    if scan_add:
                        scan_add(pairs)
                for title, nid, pub, href in rows:
                    yield NoticeItem(
                        site=self.meta.name, notice_type=notice_type,
                        native_id=nid, title=title,
                        url=_BASE + href, pub_date=pub, channel="列表页",
                    )
                count = len(rows)
                log.info("%s 第 %d 页: %d 条(增量新增 %s)", notice_type, page_no, count,
                         new if scan_new else "未启用")
                if scan_new and rows and new == 0:
                    log.info("%s 增量停止: 第 %d 页整页已见", notice_type, page_no)
                    stop.set("增量停止")
                    break
                if count == 0:
                    stop.set("翻完")
                    break  # 该类翻完
            stop.finish(full, pages)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        try:
            resp = http.http_get(self.session, url)
            if resp.status_code != 200:
                return None
            resp.encoding = resp.apparent_encoding or "utf-8"
            import html as _html
            text = _html.unescape(_TAG_RE.sub("", resp.text))
            text = re.sub(r"[ \t\r]+", " ", text)
            text = re.sub(r"\n{3,}", "\n\n", text)
            return text.strip() or None
        except Exception as e:
            log.warning("详情请求失败(%s): %s", url, e)
            return None
