"""国家能源e购(W07)。2026-12-11 实测——推翻 03 §9「没有公开可搜索的公告列表」的旧结论。

- 公开 JSONP 接口:GET /rest/service/routing/nouser/inquiry/quote/searchCmsArticleList
  ?callback=..&noticeType=..&pageNo=..&pageSize=..(必须带 callback,否则 HTTP 400);
  noticeType 1 询价采购公告、2 竞争性谈判公告、4 采购结果公告(结果类不纳入)。
- 发布量很大(询价公告半小时就有 20 条),全量翻页不现实;接口支持按标题关键词过滤(inquireName=词),
  因此采用「逐核心词查询」(与 cdt_portal 同法),条目标记 search_hit(FR-20)。
- 字段:inquireName(标题)、inquireCode、articleCode、articleUrl(公开的静态详情页)、
  publishTimeString、quotDeadlineString(报价截止 → deadline)。
"""

from __future__ import annotations

import json
import logging
import re
from typing import AsyncIterator

from . import http
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date, norm_time
from .registry import register

log = logging.getLogger("bidwatch.sites.neep")

_BASE = "https://www.neep.shop"
_API = f"{_BASE}/rest/service/routing/nouser/inquiry/quote/searchCmsArticleList"
_FALLBACK_URL = f"{_BASE}/html/portal/index-Inquiries.html"
_CATEGORIES = {"非招标公告": [("1", "询价采购公告"), ("2", "竞争性谈判公告")]}
_PAGE_SIZE = 20
_JSONP_RE = re.compile(r"^[\w$.]+\((.*)\)\s*;?$", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_list_jsonp(text: str) -> list[dict]:
    """JSONP(或纯 JSON)响应 → 公告行列表(供 scrape_list 与标定共用)。失败返回空列表。"""
    body = text.strip() if isinstance(text, str) else ""
    m = _JSONP_RE.match(body)
    try:
        j = json.loads(m.group(1) if m else body)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(j, dict) or j.get("respCode") != "0000":
        return []
    return [x for x in ((j.get("data") or {}).get("rows") or []) if isinstance(x, dict)]


def title_looks_truncated(title: str) -> bool:
    """列表里的标题被截断时以「-」「…」「...」结尾(实测样例:「…天津国能盘山发电有限责任公司-」)。"""
    t = (title or "").rstrip()
    return t.endswith(("-", "…", "...")) and len(t) > 12


def query(session, keyword: str, notice_type: str, page_no: int):
    return http.http_get(session, _API, params={
        "callback": "bwc", "noticeType": notice_type, "pageNo": str(page_no),
        "pageSize": str(_PAGE_SIZE), "inquireName": keyword})


@register
class NeepAdapter(SiteAdapter):
    meta = SiteMeta(name="neep", display_name="国家能源e购",
                    base_url=_BASE, node="http",
                    notice_types=["非招标公告"],
                    timeout_s=600,   # 逐词查询:核心词数 × 2 类目,每次请求间隔 2–5 秒
                    extra_hosts=("gd-prod.oss-cn-beijing.aliyuncs.com",),   # 详情页放在对象存储上(NFR-17)
                    min_rows=1)   # 逐词搜索:单个词可能为 0,但全部核心词都为 0 不正常

    def __init__(self, config: dict | None = None):
        self.session = http.new_session()
        self.session.headers.update({"Referer": _BASE + "/"})
        self.keywords: list[str] = list((config or {}).get("keywords") or [])
        self._warmed = False

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        if not self.keywords:
            log.warning("逐词查询需要当前词库(引擎注入),本轮无关键词")
            StopNote(ctx, "配置").set("请求失败(词库为空,无法逐词查询)").finish(False, 0)
            return
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        if not self._warmed:
            try:
                resp = http.http_get(self.session, _BASE + "/")
                self._warmed = resp.status_code == 200
            except Exception as e:
                log.warning("首页打开失败: %s", e)
                StopNote(ctx, "首页").set(f"请求失败(首页打不开: {str(e)[:60]})").finish(False, 0)
                return
        yielded: set[str] = set()
        for notice_type, cats in _CATEGORIES.items():
            for api_type, label in cats:
                for kw in self.keywords:
                    keyword_stop = None
                    for page_no in (1, 2, 3):   # 单词最多看 3 页(按时间倒序,整页已见即停)
                        try:
                            resp = query(self.session, kw, api_type, page_no)
                            if resp.status_code != 200:
                                log.warning("%s 关键词=%s HTTP %s", label, kw, resp.status_code)
                                keyword_stop = f"请求失败(HTTP {resp.status_code})"
                                break
                            rows = parse_list_jsonp(resp.text)
                        except Exception as e:
                            log.warning("%s 关键词=%s 第 %d 页失败: %s", label, kw, page_no, e)
                            keyword_stop = "请求失败"
                            break
                        if page_no == 1:
                            log.info("%s 关键词=%s: %d 条", label, kw, len(rows))
                        pairs = [((r.get("inquireName") or "").strip(),
                                  r.get("articleUrl") or _FALLBACK_URL) for r in rows]
                        stop_incremental = False
                        if scan_new and pairs:
                            new = scan_new(pairs)
                            if scan_add:
                                scan_add(pairs)
                            stop_incremental = (new == 0)
                        for r in rows:
                            title = (r.get("inquireName") or "").strip()
                            nid = str(r.get("inquireCode") or r.get("articleCode") or "")
                            if not title or not nid or nid in yielded:
                                continue
                            yielded.add(nid)
                            yield NoticeItem(
                                site=self.meta.name, notice_type=notice_type,
                                native_id=nid, title=title,
                                url=r.get("articleUrl") or _FALLBACK_URL,
                                pub_date=norm_date(r.get("publishTimeString")),
                                deadline=norm_time(r.get("quotDeadlineString")),   # 报价截止(DATA-25)
                                # 本站搜索是模糊匹配(会带回「自动消防系统」这类不相关结果),所以不能一律按搜索命中放行;
                                # 只有标题被列表截断时才标记 search_hit(FR-20),其余交给本地精确匹配
                                search_hit=title_looks_truncated(title),
                                project_no=nid,
                                channel="站内搜索",
                            )
                        if stop_incremental or len(rows) < _PAGE_SIZE:
                            break
                    else:
                        # 三页都取满且都不是整页已见:该关键词的结果被页数上限截断(FR-16)
                        keyword_stop = "页数上限(3)"
                    if keyword_stop:
                        StopNote(ctx, f"{label}/{kw}").set(keyword_stop).finish(True, 3)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """公开静态详情页 → 去标签文本;失败返回 None(不进负缓存,RR-06)。"""
        from .safety import url_allowed
        if not url_allowed(url, self.meta.base_url, self.meta.extra_hosts):
            log.warning("详情链接不在站点白名单内,不请求: %.80s", url)   # NFR-17:接口返回的地址不可信
            return None
        try:
            resp = http.http_get(self.session, url)
            if resp.status_code != 200:
                return None
            # 详情页放在对象存储上,响应头不带字符集:不显式指定就会按西欧编码解成乱码,关键词全部对不上
            resp.encoding = "utf-8"
            import html as _html
            text = _TAG_RE.sub(" ", resp.text)
            text = _html.unescape(text)
            return re.sub(r"\s+", " ", text).strip() or None
        except Exception as e:
            log.warning("详情页失败(%s): %s", url[-50:], e)
            return None
