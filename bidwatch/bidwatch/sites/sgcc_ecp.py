"""国网 ECP2.0 适配器(03 §7,已验证:拦截 ecpwcmcore XHR 取列表 JSON,详情正文穿透)。

- 列表:SPA hash 路由,拦截 URL 含 ecpwcmcore 的响应,取 JSON 里 resultValue 或 data 下的 noteList / rows
- 字段:id(noticeId)、title(noticeTitle)、noticePublishTime(publishTime)、doctype、firstPageMenuId、bidEndTime(→ deadline,DATA-25)
- 国网批次标题是概括性的,批次穿透(FR-19)主要来源;详情 URL:/ecp2.0/portal/#/doc/{doctype}/{id}_{menuId}
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from ..nodes.local import LocalBrowser
from .base import NoticeItem, SiteAdapter, SiteMeta
from .normalize import norm_date, norm_time
from .registry import register
from .registry import register

log = logging.getLogger("bidwatch.sites.sgcc")

_BASE = "https://ecp.sgcc.com.cn"
LIST_URL = f"{_BASE}/ecp2.0/portal/#/list/list-spe/2018032600289606_1_2018032700291334"


def extract_rows(captured_jsons: list) -> list[dict]:
    """从拦截到的响应 JSON 里提取公告行。

    实测形态(2026-12-10 夹具):data.noteList / data.rows / resultValue.noteList / resultValue.rows,
    以及 getList 响应的 resultValue.list(03 文档旧口径没有这一形态)。
    """
    rows: list[dict] = []
    for j in captured_jsons:
        if not isinstance(j, dict):
            continue
        candidates: list = []
        data = j.get("data")
        rv = j.get("resultValue")
        if isinstance(data, dict):
            candidates += [data.get("noteList"), data.get("rows")]
        if isinstance(rv, dict):
            candidates.append(rv.get("list"))   # 2026-12-10 实测:getList/1 响应的真实形态
            inner = rv.get("data")
            if isinstance(inner, dict):
                candidates += [inner.get("noteList"), inner.get("rows")]
            candidates += [rv.get("noteList"), rv.get("rows")]
        for c in candidates:
            if isinstance(c, list):
                rows.extend(x for x in c if isinstance(x, dict))
    seen, out = set(), []
    for r in rows:
        rid = str(r.get("id") or r.get("noticeId") or "")
        title = (r.get("title") or r.get("noticeTitle") or "").strip()
        if not rid or not title or rid in seen:
            continue
        seen.add(rid)
        out.append(r)
    return out


def extract_rows_text(text: str) -> list[dict]:
    """extract_rows 的文本入口(标定 selftest 夹具是原始响应文本)。"""
    try:
        j = json.loads(text) if isinstance(text, str) else text
    except (json.JSONDecodeError, ValueError):
        return []
    return extract_rows([j]) if j else []


def detail_url(row: dict) -> str | None:
    doctype = row.get("doctype")
    menu = row.get("firstPageMenuId")
    rid = row.get("id") or row.get("noticeId")
    if not (doctype and rid):
        return None
    suffix = f"{rid}_{menu}" if menu else str(rid)
    return f"{_BASE}/ecp2.0/portal/#/doc/{doctype}/{suffix}"


@register
@register
class SgccEcpAdapter(SiteAdapter):
    meta = SiteMeta(name="sgcc", display_name="国家电网ECP2.0",
                    base_url=_BASE, node="local",
                    notice_types=["招标公告"],
                    timeout_s=420,
                    body_access="metadata")   # 详情页只有标题与项目元信息,招标内容在须登录才能下载的附件里
    api_patterns = ["ecpwcmcore"]   # SITE-G8

    def __init__(self, config: dict | None = None):
        self.headless = bool((config or {}).get("headless", True))

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        items: list[NoticeItem] = []
        async with LocalBrowser(headless=self.headless) as lb:
            page = await lb.new_page()
            captured: list = []

            async def on_response(resp):
                if "ecpwcmcore" in resp.url:
                    try:
                        captured.append(await resp.json())
                    except Exception:
                        pass

            page.on("response", on_response)
            try:
                await page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass   # SPA 加载事件可能不齐,以拦截结果为准
            await page.wait_for_timeout(6000)
            page.remove_listener("response", on_response)

            rows = extract_rows(captured)
            log.info("国网列表拦截: %d 个响应, %d 条公告", len(captured), len(rows))
            for row in rows[:window.max_pages * 20]:
                rid = str(row.get("id") or row.get("noticeId"))
                items.append(NoticeItem(
                    site=self.meta.name, notice_type="招标公告",
                    native_id=rid,
                    title=(row.get("title") or row.get("noticeTitle") or "").strip(),
                    url=detail_url(row) or LIST_URL,
                    pub_date=norm_date(row.get("noticePublishTime") or row.get("publishTime")),
                    deadline=norm_time(row.get("bidEndTime")),   # DATA-25
                ))

            # 详情富化(批次穿透主来源):逐条开详情页取正文
            for it in items:
                if not it.url.startswith("http"):
                    continue
                try:
                    p2 = await lb.new_page()
                    await p2.goto(it.url, wait_until="domcontentloaded", timeout=30000)
                    await p2.wait_for_timeout(1500)
                    text = await p2.evaluate("() => document.body ? document.body.innerText : ''")
                    if text and text.strip():
                        it.content = text.strip()[:20000]
                    await p2.close()
                except Exception as e:
                    log.debug("国网详情失败(%s): %s", it.title[:24], e)
        for it in items:
            yield it

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """详情页文本(2026-12-11 实测:页面上只有标题与项目元信息,招标内容在附件里,附件须登录才能下载——
        所以国网的批次穿透只能匹配标题与元信息;页面常把标题断成两行,因此附带去空白版)。"""
        from .pdf_text import raw_and_compact
        async with LocalBrowser(headless=self.headless) as lb:
            page = await lb.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(3000)
                text = await page.evaluate("() => document.body ? document.body.innerText : ''")
                return raw_and_compact(text, max_chars=8000)
            except Exception as e:
                log.warning("国网详情打开失败(%s): %s", url, e)
                return None
