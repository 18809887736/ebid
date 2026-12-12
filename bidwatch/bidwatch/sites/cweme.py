"""犀维(cweme)适配器(03 §4)。

列表(已验证):GET 列表页拿会话 → POST indexController/getList;无反爬。
  响应 data[] 里有两个标识:id(数字)与 gg_id(十六进制)。
时间窗(U2,2026-12-11 已实测):startDate/endDate 按发布时间过滤,响应 count 为窗内总数;
  只在停摆补漏轮与 --from 手动窗口时使用,常规轮次靠「首页 + FR-42 增量停止」。

详情(2026-12-11 实测;纠正了此前「直接 GET 详情页取正文」的错误做法):
  详情页 zbggDetail.jsp / fzbggDetail.jsp 是模板外壳,静态 HTML 里只有菜单和样式,
  标题与正文都不在——此前批次穿透拿到的就是这一堆无关文字,结果是「取不到正文」却被当成「正文已取且未命中」。
  真实机制:POST indexController/fzggDetail {id: 数字 id} → JSON(标题、项目概况、地区、招标人、
  代理机构、pdf_url 等 85 个字段);招标、变更、非招标三类详情模板调的都是这一个接口。
  **接口只认数字 id,传 gg_id 会返回空**;所以公告标识与详情链接一律用数字 id。
  正文在 PDF 附件里:https://bid.cdt-ec.com/dtdzzb/cgUploadController.do?openFileByIdOut&id=<pdf_url 里的 objId>
  (公开可下;接口原样给的 downLoadFileOut 地址返回的是登录页)。PDF 用 PyMuPDF 提取文字。
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
from typing import AsyncIterator

from . import http
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date, norm_time
from .pdf_text import extract_pdf_text, pdf_lib_available
from .registry import register

log = logging.getLogger("bidwatch.sites.cweme")

_BASE = "https://www.cweme.cn"
_LIST_URL = f"{_BASE}/cweme-index/webpage/jsp/zbggList.jsp"
_API_URL = f"{_BASE}/cweme-index/indexController/getList"
_DETAIL_API = f"{_BASE}/cweme-index/indexController/fzggDetail"
_PDF_URL = "https://bid.cdt-ec.com/dtdzzb/cgUploadController.do?openFileByIdOut&id="
_CATEGORIES = {"招标公告": "0", "变更公告": "1", "非招标公告": "4"}
_LIMIT = 30
_TAG_RE = re.compile(r"<[^>]+>")
_DETAIL_FIELDS = (
    ("pro_overvier", "项目概况"), ("pro_area", "项目地区"), ("bid_tenderer", "招标人"),
    ("bid_agency", "代理机构"), ("pro_quali_examin", "资格审查"), ("publish_time", "发布时间"),
    ("deadline", "截止时间"), ("bid_end_time", "投标截止时间"), ("message_no", "招标编号"),
    ("message_content", "内容"),
)


def parse_list_json(text: str) -> list[dict]:
    """getList 响应 → 公告行 dict 列表(供 scrape_list 与标定共用)。解析失败返回空列表。"""
    try:
        return (json.loads(text) or {}).get("data") or []
    except (json.JSONDecodeError, ValueError):
        return []


def native_id_of(item: dict) -> str:
    """站点内标识:数字 id(详情接口只认它);没有时退回 gg_id。"""
    return str(item.get("id") or item.get("gg_id") or "").strip()


def detail_page_of(notice_type: str) -> str:
    return "fzbggDetail" if notice_type == "非招标公告" else "zbggDetail"


def detail_url(native_id: str, notice_type: str) -> str:
    return f"{_BASE}/cweme-index/webpage/jsp/{detail_page_of(notice_type)}.jsp?id={native_id}"


def pdf_obj_id(pdf_url: str | None) -> str | None:
    """从详情接口的 pdf_url 里取附件标识(…&objId=XXXX)。"""
    m = re.search(r"[?&]objId=([A-Za-z0-9_\-]+)", str(pdf_url or ""))
    return m.group(1) if m else None


def detail_text(data, pdf_body: str | None = None) -> str | None:
    """fzggDetail 的 JSON(可加 PDF 正文)→ 可供关键词匹配的文本;没有标题视为取不到。"""
    if not isinstance(data, dict) or not str(data.get("message_title") or "").strip():
        return None
    parts = [str(data["message_title"]).strip()]
    for key, label in _DETAIL_FIELDS:
        value = data.get(key)
        if value in (None, ""):
            continue
        value = re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", str(value)))).strip()   # 含 &nbsp;
        if value and value != "无文本内容":
            parts.append(f"{label}:{value}")
    if pdf_body:
        parts.append(f"正文:{pdf_body}")
    return "\n".join(parts)


@register
class CwemeAdapter(SiteAdapter):
    meta = SiteMeta(name="cweme", display_name="大唐集团电商(犀维)",
                    base_url=_BASE, node="http",
                    notice_types=list(_CATEGORIES),
                    supports_time_query=True,
                    timeout_s=600,   # 批次穿透要逐条取详情与 PDF
                    min_rows=20)   # 三类各一页,通常 90 条以上

    def __init__(self, config: dict | None = None):
        self.session = http.new_session()
        self._warmed = False
        self._pdf_warned = False

    def _warm(self) -> bool:
        if self._warmed:
            return True
        try:
            resp = http.http_get(self.session, _LIST_URL)   # 先开列表页拿同源会话 Cookie
            self._warmed = resp.status_code == 200
        except Exception as e:
            log.warning("列表页打开失败: %s", e)
        return self._warmed

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        scan_new = (ctx or {}).get("scan_new")
        scan_add = (ctx or {}).get("scan_add")
        if not self._warm():
            log.warning("犀维会话未建立,本轮跳过")
            StopNote(ctx, "会话").set("请求失败(列表页打不开,会话未建立)").finish(False, 0)
            return
        use_window = bool(getattr(window, "is_catchup", False))
        start_date = window.start.strftime("%Y-%m-%d %H:%M:%S") if use_window else ""
        end_date = window.end.strftime("%Y-%m-%d %H:%M:%S") if use_window else ""
        if use_window:
            log.info("时间窗取数 %s ~ %s(页上限 %d)", start_date, end_date, window.max_pages)
        for notice_type, messagetype in _CATEGORIES.items():
            stop = StopNote(ctx, notice_type)
            full = False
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
                        stop.set(f"请求失败(HTTP {resp.status_code})")
                        break
                    items = parse_list_json(resp.text)
                except Exception as e:
                    log.warning("%s 第 %d 页接口失败: %s", notice_type, page_no, e)
                    stop.set("请求失败")
                    break
                full = len(items) >= _LIMIT
                log.info("%s 第 %d 页: %d 条", notice_type, page_no, len(items))
                # FR-42 增量停止:整页均已扫描见过 → 本页照常产出后停止翻页(接口按发布时间倒序)
                pairs = [((it.get("message_title") or "").strip(), detail_url(native_id_of(it), notice_type))
                         for it in items if native_id_of(it)]
                stop_incremental = False
                if scan_new and pairs:
                    new = scan_new(pairs)
                    if scan_add:
                        scan_add(pairs)
                    stop_incremental = (new == 0)
                for it in items:
                    title = (it.get("message_title") or "").strip()
                    nid = native_id_of(it)
                    if not title or not nid:
                        continue
                    yield NoticeItem(
                        site=self.meta.name, notice_type=notice_type,
                        native_id=nid, title=title, url=detail_url(nid, notice_type),
                        pub_date=norm_date(it.get("publish_time")),
                        deadline=norm_time(it.get("deadline")),   # DATA-25 一级字段
                        purchaser=(it.get("bid_tenderer") or "").strip() or None,
                        project_no=(str(it.get("message_no") or "").strip()) or None,
                        channel="时间窗接口" if use_window else "列表接口",
                    )
                if stop_incremental:
                    log.info("%s 增量停止: 第 %d 页整页已见", notice_type, page_no)
                    stop.set("增量停止")
                    break
                if len(items) < _LIMIT:
                    stop.set("翻完")
                    break  # 该类翻完
            stop.finish(full, window.max_pages)

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """批次穿透用:详情接口的结构化字段 + PDF 正文。取不到返回 None(不进负缓存,下一轮重试,RR-06)。"""
        m = re.search(r"[?&]id=([A-Za-z0-9_\-]+)", url or "")
        if not m:
            return None
        nid = m.group(1)
        try:
            if not self._warm():
                return None
            resp = http.http_post(self.session, _DETAIL_API, data={"id": nid})
            if resp.status_code != 200:
                return None
            try:
                data = json.loads(resp.text)
            except (json.JSONDecodeError, ValueError):
                return None
            if not isinstance(data, dict) or not data.get("message_title"):
                return None   # 接口返回 null:标识不对或公告已撤下,不能当成「正文已取」
            pdf_body = None
            obj = pdf_obj_id(data.get("pdf_url"))
            if obj:
                if not pdf_lib_available():
                    if not self._pdf_warned:
                        self._pdf_warned = True
                        log.warning("未安装 PyMuPDF,犀维公告的 PDF 正文无法读取,只用标题与项目概况等字段判断")
                else:
                    try:
                        presp = http.http_get(self.session, _PDF_URL + obj)
                        pdf_body = extract_pdf_text(presp.content)
                    except Exception as e:
                        log.debug("PDF 取回失败(%s): %s", obj, e)
            return detail_text(data, pdf_body)
        except Exception as e:
            log.warning("详情请求失败(id=%s): %s", nid, e)
            return None
