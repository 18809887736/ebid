"""国网电工交易专区(W09,SITE-14)。2026-12-11 实测:公开可取,纯 HTTP 即可,不需要浏览器。

- 门户 GET /portal/ 取会话 Cookie → POST /ecpwcmcore/index/noteList(JSON 体)。
  注意 /ecp2.0/ecpwcmcore/... 这组路径在本站是 404(与 ECP2.0 不同)。
- 类目菜单号沿用 ECP2.0:招标公告 2018032700291334(资格预审 2018032700290425、非招标采购 2018032900295987 已验证可取,暂不纳入)。
- 列表字段:id(noticeId)、title、noticePublishTime、doctype、openbidTime(开标时间→deadline)、bidOrg(招标人)。
- 详情页:/portal/#/doc/{doctype}/{id}_{菜单号}(实测可直达);
  正文接口:POST /ecpwcmcore/index/getNoticeBid(JSON 体=公告 id 字符串)→ resultValue.notice,供批次穿透(FR-19)。
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from . import http
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date, norm_time
from .registry import register

log = logging.getLogger("bidwatch.sites.sgcc_etp")

_BASE = "https://sgccetp.com.cn"
_PORTAL = f"{_BASE}/portal/"
_API = f"{_BASE}/ecpwcmcore/index/noteList"
_DETAIL_API = f"{_BASE}/ecpwcmcore/index/getNoticeBid"
_MENUS = {"招标公告": "2018032700291334"}
_PAGE_SIZE = 20


def _list_body(menu: str, page_no: int) -> dict:
    return {"index": page_no, "size": _PAGE_SIZE, "firstPageMenuId": menu, "purOrgStatus": "",
            "purOrgCode": "", "purType": "", "noticeType": "", "orgId": "", "key": "", "orgName": ""}


def parse_notice_list(text: str) -> list[dict]:
    """noteList 响应 → 公告行(供 scrape_list 与标定共用)。失败返回空列表。"""
    try:
        j = json.loads(text) if isinstance(text, str) else text
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(j, dict) or not j.get("successful"):
        return []
    rv = j.get("resultValue") or {}
    return [x for x in (rv.get("noteList") or []) if isinstance(x, dict)]


def list_total(text: str) -> int | None:
    try:
        return int((json.loads(text).get("resultValue") or {}).get("count"))
    except Exception:
        return None


def detail_url(row: dict, menu: str) -> str:
    rid = str(row.get("id") or row.get("noticeId") or "")
    doctype = str(row.get("doctype") or "doci-bid")
    return f"{_BASE}/portal/#/doc/{doctype}/{rid}_{menu}"


def notice_text_from_detail(text: str) -> str | None:
    """getNoticeBid 响应 → 可供关键词匹配的文本(把 notice 对象的各字段值拼成行)。"""
    try:
        j = json.loads(text) if isinstance(text, str) else text
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(j, dict) or not j.get("successful"):
        return None
    notice = (j.get("resultValue") or {}).get("notice") or {}
    parts = []
    for k, v in notice.items():
        if v not in (None, "", []) and isinstance(v, (str, int, float)):
            parts.append(f"{k}: {v}")
    return "\n".join(parts) or None


@register
class SgccEtpAdapter(SiteAdapter):
    meta = SiteMeta(name="sgcc_etp", display_name="国网电工交易专区",
                    base_url=_BASE, node="http",
                    notice_types=list(_MENUS), min_rows=15)   # 单页 20 条

    def __init__(self, config: dict | None = None):
        self.session = http.new_session()

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        try:
            resp = await _to_thread(http.http_get, self.session, _PORTAL)
            if resp.status_code != 200:
                log.warning("门户 HTTP %s,会话可能不完整", resp.status_code)
        except Exception as e:
            # 必须回报失败:只写一条警告就返回空结果,会被当成「真空窗」而不告警(2026-12-12 实测连接超时即如此)
            log.warning("门户打开失败: %s", e)
            StopNote(ctx, "门户").set(f"请求失败(门户打不开: {str(e)[:60]})").finish(False, 0)
            return
        for notice_type, menu in _MENUS.items():
            stop = StopNote(ctx, notice_type)
            full = False
            for page_no in range(1, window.max_pages + 1):
                try:
                    resp = await _to_thread(http.http_post, self.session, _API, json=_list_body(menu, page_no))
                    if resp.status_code != 200:
                        log.warning("%s 接口 HTTP %s", notice_type, resp.status_code)
                        stop.set(f"请求失败(HTTP {resp.status_code})")
                        break
                    items = parse_notice_list(resp.text)
                except Exception as e:
                    log.warning("%s 第 %d 页接口失败: %s", notice_type, page_no, e)
                    stop.set("请求失败")
                    break
                full = len(items) >= _PAGE_SIZE
                if page_no == 1:
                    log.info("%s 窗内总数 %s", notice_type, list_total(resp.text))
                pairs = [((it.get("title") or "").strip(), detail_url(it, menu)) for it in items]
                stop_incremental = False
                if scan_new and pairs:
                    new = scan_new(pairs)
                    if scan_add:
                        scan_add(pairs)
                    stop_incremental = (new == 0)
                count = 0
                for it in items:
                    title = (it.get("title") or "").strip()
                    rid = str(it.get("id") or it.get("noticeId") or "")
                    if not title or not rid:
                        continue
                    yield NoticeItem(
                        site=self.meta.name, notice_type=notice_type,
                        native_id=rid, title=title, url=detail_url(it, menu),
                        pub_date=norm_date(it.get("noticePublishTime")),
                        deadline=norm_time(it.get("openbidTime")),   # 开标时间(DATA-25)
                        purchaser=(it.get("bidOrg") or "").strip() or None,
                        project_no=(str(it.get("businessInfo") or it.get("code") or "").strip()) or None,
                        channel="接口列表",
                    )
                    count += 1
                log.info("%s 第 %d 页: %d 条", notice_type, page_no, count)
                if stop_incremental:
                    log.info("%s 增量停止: 第 %d 页整页已见", notice_type, page_no)
                    stop.set("增量停止")
                    break
                if len(items) < _PAGE_SIZE:
                    stop.set("翻完")
                    break   # 翻完
            stop.finish(full, window.max_pages)
        await _to_thread(http.polite_sleep)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """批次穿透用:从详情 URL 取公告 id,调正文接口;失败返回 None(不进负缓存,RR-06)。"""
        import re
        m = re.search(r"/doc/[^/]+/(\d+)_", url)
        if not m:
            return None
        try:
            resp = await _to_thread(http.http_post, self.session, _DETAIL_API, json=m.group(1))
            if resp.status_code != 200:
                return None
            return notice_text_from_detail(resp.text)
        except Exception as e:
            log.warning("详情接口失败(%s): %s", url[-40:], e)
            return None


async def _to_thread(fn, *args, **kw):
    """适配器是异步生成器,而 HTTP 助手是同步的;放到线程里执行,保持与其他适配器一致的事件循环用法。"""
    import asyncio
    return await asyncio.to_thread(fn, *args, **kw)
