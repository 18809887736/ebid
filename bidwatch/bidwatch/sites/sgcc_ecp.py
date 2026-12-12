"""国网 ECP2.0 适配器(03 §7;2026-12-11 实测后重写列表通道)。

- 列表:打开门户后,在页面上下文内 POST /ecp2.0/ecpwcmcore//index/noteList
  {index, size, firstPageMenuId=2018032700291334(招标公告及投标邀请书), …},单页最多 50 条。
  旧做法是拦截页面自己发出的第一页请求,只能拿到 20 条、不能翻页。
- 列表不是严格按发布时间排序的(相邻页的时间范围会重叠),所以不能用「整页已见即停」(FR-42),
  按固定页数取,重复由库里的去重吸收。
- 字段:id(noticeId)、title、noticePublishTime、doctype、firstPageMenuId、bidEndTime(→ deadline)、publishOrgName。
- 详情页 /ecp2.0/portal/#/doc/{doctype}/{id}_{菜单号} 只有标题与项目元信息,招标内容在须登录才能下载的附件里
  (body_access="metadata"):列表阶段不逐条打开详情页,只在标题含概括词、引擎要求取详情时才打开。
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from ..nodes.local import LocalBrowser
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date, norm_time
from .pdf_text import raw_and_compact
from .registry import register

log = logging.getLogger("bidwatch.sites.sgcc")

_BASE = "https://ecp.sgcc.com.cn"
LIST_URL = f"{_BASE}/ecp2.0/portal/#/list/list-spe/2018032600289606_1_2018032700291334"
_LIST_API = "/ecp2.0/ecpwcmcore//index/noteList"
_MENU_ID = "2018032700291334"   # 招标公告及投标邀请书
_PAGE_SIZE = 50

_POST_JS = """
async ([url, body]) => {
    try {
        const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify(body)});
        return [r.status, await r.text()];
    } catch (e) { return [-1, 'ERR ' + e.message]; }
}
"""


def list_body(page_no: int, size: int = _PAGE_SIZE, menu: str = _MENU_ID) -> dict:
    return {"index": page_no, "size": size, "firstPageMenuId": menu, "purOrgStatus": "",
            "purOrgCode": "", "purType": "", "noticeType": "", "orgId": "", "key": "", "orgName": ""}


def extract_rows(captured_jsons: list) -> list[dict]:
    """从列表响应 JSON 里提取公告行。

    实测形态:data.noteList / data.rows / resultValue.noteList / resultValue.rows,
    以及页面首屏 getList 响应的 resultValue.list(是导航菜单,靠 id/title 守卫过滤掉)。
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
            candidates.append(rv.get("list"))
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


def row_to_fields(row: dict) -> dict | None:
    """列表行 → 统一字段(供 scrape_list 与测试共用);缺标识或拼不出详情链接返回 None。"""
    url = detail_url(row)
    rid = str(row.get("id") or row.get("noticeId") or "")
    title = (row.get("title") or row.get("noticeTitle") or "").strip()
    if not url or not rid or not title:
        return None
    return {"native_id": rid, "title": title, "url": url,
            "pub_date": norm_date(row.get("noticePublishTime") or row.get("publishTime")),
            "deadline": norm_time(row.get("bidEndTime")),   # DATA-25
            "purchaser": (str(row.get("publishOrgName") or "").strip()) or None,
            "channel": "接口列表"}


@register
class SgccEcpAdapter(SiteAdapter):
    meta = SiteMeta(name="sgcc", display_name="国家电网ECP2.0",
                    base_url=_BASE, node="local",
                    notice_types=["招标公告"],
                    timeout_s=420,
                    body_access="metadata",   # 详情页只有标题与项目元信息,招标内容在须登录才能下载的附件里
                    min_rows=20)   # 单页 50 条
    api_patterns = ["ecpwcmcore"]   # SITE-G8

    def __init__(self, config: dict | None = None):
        self.headless = bool((config or {}).get("headless", True))
        self.menu_id: str = (config or {}).get("menu_id") or _MENU_ID

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        max_pages = max(1, int(window.max_pages))
        stop = StopNote(ctx, "招标公告")
        full = False
        async with LocalBrowser(headless=self.headless) as lb:
            page = await lb.new_page()
            async def fetch(page_no: int):
                """调一次列表接口:成功返回 (200, 解析后的 JSON, ""),失败返回 (状态码, None, 原因)。"""
                try:
                    status, text = await page.evaluate(_POST_JS, [_LIST_API, list_body(page_no, menu=self.menu_id)])
                except Exception as e:
                    return 0, None, f"请求异常: {str(e)[:80]}"
                if status != 200:
                    return status, None, f"HTTP {status}"
                try:
                    data = json.loads(text)
                except (json.JSONDecodeError, ValueError):
                    return status, None, "返回非 JSON"
                if not isinstance(data, dict) or data.get("successful") is not True:
                    return status, None, f"接口未就绪({str(data)[:60]!r})"
                return status, data, ""

            try:
                await page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass   # SPA 加载事件可能不齐,以接口结果为准
            # 确定性等待(FR-15):页面刚打开时会话还没建立,接口会拒绝或返回非预期内容。
            # 不固定等 6 秒,而是每秒试一次第 1 页,直到接口正常回应为止,最多约 20 秒。
            status, data, error = await fetch(1)
            attempts = 0
            while data is None and attempts < 20:
                attempts += 1
                await page.wait_for_timeout(1000)
                status, data, error = await fetch(1)
            if attempts:
                log.info("国网列表接口在第 %d 次重试时就绪", attempts + 1)

            full = False
            page_no = 1
            while data is not None and page_no <= max_pages:
                rows = extract_rows([data])
                full = len(rows) >= _PAGE_SIZE
                if page_no == 1:
                    log.info("国网列表: 本页 %d 条 / 该类目总数 %s", len(rows),
                             (data.get("resultValue") or {}).get("count"))
                for row in rows:
                    fields = row_to_fields(row)
                    if fields:
                        yield NoticeItem(site=self.meta.name, notice_type="招标公告", **fields)
                if len(rows) < _PAGE_SIZE:
                    stop.set("翻完")
                    break   # 翻完
                if page_no == max_pages:
                    break
                await page.wait_for_timeout(1500)   # 礼貌间隔(01 §3)
                page_no += 1
                status, data, error = await fetch(page_no)
            if data is None:
                log.warning("国网列表接口第 %d 页取数失败: %s", page_no, error)
                stop.set(f"请求失败({error})")
        stop.finish(full, max_pages)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """详情页文本(2026-12-11 实测:页面上只有标题与项目元信息,招标内容在附件里,附件须登录才能下载——
        所以国网的批次穿透只能匹配标题与元信息;页面常把标题断成两行,因此附带去空白版)。"""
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
