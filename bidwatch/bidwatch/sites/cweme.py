"""犀维(cweme)适配器(03 §4,已验证:无反爬,GET 列表页拿会话 → 页内 POST getList)。

- 接口:POST https://www.cweme.cn/cweme-index/indexController/getList
  表单:page / limit / messagetype(0 招标 / 1 变更 / 4 非招标)/ message_title / startDate / endDate…
- 响应 data[]:gg_id(or id)、message_title、publish_time、deadline、message_no、pro_bidding_mothod、bid_tenderer
  时间字段可能是毫秒时间戳或字符串,两者都归一化(DATA-25:deadline 一级字段)。
- 详情:zbggDetail.jsp?id= (招标/变更)、fzbggDetail.jsp?id= (非招标);备选接口 pendingGxnotice/selectall 待实测(U5)。
- 时间窗参数 startDate/endDate 未实测(U2),本期留空,靠 pub_date_span 过滤。
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from . import http
from .base import NoticeItem, SiteAdapter, SiteMeta
from .normalize import norm_date, norm_time
from .registry import register

log = logging.getLogger("bidwatch.sites.cweme")

_BASE = "https://www.cweme.cn"
_LIST_URL = f"{_BASE}/cweme-index/webpage/jsp/zbggList.jsp"
_API_URL = f"{_BASE}/cweme-index/indexController/getList"
_CATEGORIES = {"招标公告": "0", "变更公告": "1", "非招标公告": "4"}
_LIMIT = 30


def parse_list_json(text: str) -> list[dict]:
    """getList 响应 → 公告行 dict 列表(供 scrape_list 与标定共用)。解析失败返回空列表。"""
    try:
        return (json.loads(text) or {}).get("data") or []
    except (json.JSONDecodeError, ValueError):
        return []


@register
class CwemeAdapter(SiteAdapter):
    meta = SiteMeta(name="cweme", display_name="大唐集团电商(犀维)",
                    base_url=_BASE, node="http",
                    notice_types=list(_CATEGORIES),
                    supports_time_query=True)   # U2 已实测(2026-12-11):startDate/endDate 按发布时间过滤,
                                             # 响应 count 为窗内总数;仅日期或带时分秒均可

    def __init__(self, config: dict | None = None):
        self.session = http.new_session()
        self._warmed = False

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        if not self._warmed:
            # 先开列表页拿同源会话 Cookie(03 §4 已验证流程)
            try:
                resp = http.http_get(self.session, _LIST_URL)
                self._warmed = resp.status_code == 200
                if not self._warmed:
                    log.warning("列表页 HTTP %s,会话可能不完整", resp.status_code)
            except Exception as e:
                log.warning("列表页打开失败: %s", e)
                return
        # U2:停摆补漏轮(is_catchup,含 --from 手动窗口)按时间窗精确取数;
        # 常规轮次不带时间窗,靠「首页 + FR-42 增量停止」(已实站验证的路径不改动)
        use_window = bool(getattr(window, "is_catchup", False))
        start_date = window.start.strftime("%Y-%m-%d %H:%M:%S") if use_window else ""
        end_date = window.end.strftime("%Y-%m-%d %H:%M:%S") if use_window else ""
        if use_window:
            log.info("时间窗取数 %s ~ %s(页上限 %d)", start_date, end_date, window.max_pages)
        for notice_type, messagetype in _CATEGORIES.items():
            for page_no in range(1, window.max_pages + 1):
                try:
                    resp = http.http_post(
                        self.session, _API_URL,
                        data={"page": str(page_no), "limit": str(_LIMIT), "messagetype": messagetype,
                              "message_title": "", "startDate": start_date, "endDate": end_date,
                              "bid_tenderer": "", "message_no": "", "pro_bidding_mothod": ""},
                    )
                    if resp.status_code != 200:
                        log.warning("%s 接口 HTTP %s", notice_type, resp.status_code)
                        break
                    items = parse_list_json(resp.text)
                except Exception as e:
                    log.warning("%s 第 %d 页接口失败: %s", notice_type, page_no, e)
                    break
                log.info("%s 第 %d 页: %d 条", notice_type, page_no, len(items))
                # FR-42 增量停止:整页均已扫描见过 → 本页照常产出后停止翻页(接口按发布时间倒序)
                pairs = []
                for it in items:
                    t = (it.get("message_title") or "").strip()
                    gid = str(it.get("gg_id") or it.get("id") or "")
                    if t and gid:
                        page = "fzbggDetail" if notice_type == "非招标公告" else "zbggDetail"
                        pairs.append((t, f"{_BASE}/cweme-index/webpage/jsp/{page}.jsp?id={gid}"))
                stop_incremental = False
                if scan_new and pairs:
                    new = scan_new(pairs)
                    if scan_add:
                        scan_add(pairs)
                    stop_incremental = (new == 0)
                for it in items:
                    gg_id = str(it.get("gg_id") or it.get("id") or "")
                    title = (it.get("message_title") or "").strip()
                    if not title or not gg_id:
                        continue
                    detail_page = "fzbggDetail" if notice_type == "非招标公告" else "zbggDetail"
                    yield NoticeItem(
                        site=self.meta.name, notice_type=notice_type,
                        native_id=gg_id, title=title,
                        url=f"{_BASE}/cweme-index/webpage/jsp/{detail_page}.jsp?id={gg_id}",
                        pub_date=norm_date(it.get("publish_time")),
                        deadline=norm_time(it.get("deadline")),   # DATA-25 一级字段
                        purchaser=(it.get("bid_tenderer") or "").strip() or None,
                    )
                if stop_incremental:
                    log.info("%s 增量停止: 第 %d 页整页已见", notice_type, page_no)
                    break
                if len(items) < _LIMIT:
                    break  # 该类翻完

    async def scrape_detail(self, ctx, url: str) -> str | None:
        try:
            resp = http.http_get(self.session, url)
            if resp.status_code != 200:
                return None
            resp.encoding = resp.apparent_encoding or "utf-8"
            import html as _html
            import re as _re
            text = _html.unescape(_re.sub(r"<[^>]+>", " ", resp.text))
            text = _re.sub(r"[ \t\r]+", " ", text)
            text = _re.sub(r"\n{3,}", "\n\n", text)
            return text.strip() or None
        except Exception as e:
            log.warning("详情请求失败(%s): %s", url, e)
            return None
