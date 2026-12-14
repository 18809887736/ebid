"""华电适配器(03 §6,node=local Playwright;配方 1+2+3,均已真站复核/实测)。

取数通道(2026-12-10 实测定案):
- 入口页加载过瑞数(无头须用完整 Chromium 新无头——channel="chromium",见 nodes/local.py);
- 公告列表在同源静态帧页:/staticPage/zxzbggJT.html(招标)、cgjtxm.html / zxcgxx.html(非招标),
  页面上下文内 fetch 即可取(动态 JSP 端点 queryWebZbgg 会被瑞数挑战,不可用);
- 行内 toGetContent('X')/gotoInfo('X') → /staticPage/X 直链(配方 2);toGetContentCg 是招标人链接,排除;
- 发布日期:行内日期列,兜底直链路径日期(配方 3);native_id = /staticPage/ 路径(SITE-G2);
- 详情与截止时间:页面上下文 fetch /staticPage/ 详情(无挑战),截「递交/报价截止时间」(DATA-25)+ 正文(穿透 FR-19)。

已知限制(03 §6):静态列表只含最新 ~10-20 条,FR-05 的补漏加深翻页对华电不可用;
变更公告不在静态列表内(SITE-12 待定)。改版判定:三个静态页 fetch 全失败或全部无行 → blocked/empty 区分。
"""

from __future__ import annotations

import logging
import re
import time
from typing import AsyncIterator

from ..nodes.local import LocalBrowser
from .base import NoticeItem, SiteAdapter, SiteMeta, StopNote
from .normalize import norm_date
from .registry import register

log = logging.getLogger("bidwatch.sites.chdtp")

_BASE = "https://www.chdtp.com"
_ENTRY = f"{_BASE}/"   # 首页:其同源 iframe 渲染着三个公告静态列表(2026-12-10 复核)

# (notice_type, 静态列表帧标记)
_LIST_FRAMES: list[tuple[str, str]] = [
    ("招标公告", "/staticPage/zxzbggJT.html"),
    ("非招标公告", "/staticPage/cgjtxm.html"),
    ("非招标公告", "/staticPage/zxcgxx.html"),
]

_RE_LINK = re.compile(r"toGetContent\('([^']+)'\)|gotoInfo\('([^']+)'\)")
_RE_ROW_DATE = re.compile(r"\[?(20\d{2}-\d{1,2}-\d{1,2})\]?")
_RE_PATH_DATE = re.compile(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})")
_RE_DEADLINE = re.compile(
    r"(递交截止时间|报价截止时间|投标截止时间|报名截止时间|响应文件递交截止时间)[：:]\s*"
    r"([0-9]{4}-[0-9]{1,2}-[0-9]{1,2}[ ][0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)"
)
_TAG_RE = re.compile(r"<[^>]+>")

_FETCH_JS = "async (u) => { try { const r = await fetch(u); return await r.text(); } catch (e) { return null; } }"


def parse_list_rows(html: str) -> list[tuple[str, str, str]]:
    """从静态列表页 HTML 提取 (title, date_str, detail_path)。href 值含单引号,按定界符取属性。"""
    def _attr(src: str, name: str) -> str | None:
        m = re.search(name + r'="([^"]*)"', src) or re.search(name + r"='([^']*)'", src)
        return m.group(1) if m else None

    out: list[tuple[str, str, str]] = []
    for tag in re.finditer(r"<a\b[^>]*>.*?</a>", html or "", re.DOTALL):
        src = tag.group(0)
        href, title = _attr(src, "href"), _attr(src, "title")
        if not href or not title:
            continue
        title = title.strip()
        m = _RE_LINK.search(href)
        if not m:
            continue
        path = (m.group(1) or m.group(2)).lstrip("/")
        row_ctx = html[max(0, tag.start() - 300): tag.end() + 300]
        dm = _RE_ROW_DATE.search(_TAG_RE.sub("", row_ctx))
        date_str = dm.group(1) if dm else ""
        out.append((title, date_str, path))
    return out


def detail_deadline(body: str | None) -> str | None:
    """详情正文里的截止时间(DATA-25):递交/报价/投标/报名截止。

    原始 HTML 里标签名与数值常被 span 隔开——先去标签/还原实体再匹配。
    """
    if not body:
        return None
    import html as _html
    text = _html.unescape(_TAG_RE.sub(" ", body))
    text = re.sub(r"\s+", " ", text)
    m = _RE_DEADLINE.search(text)
    return m.group(2) if m else None


def extract_body_text(raw: str | None) -> str | None:
    """「正文」至「关于我们」之间的文本;无标记时退化为去标签全文。"""
    if not raw:
        return None
    import html as _html
    text = _html.unescape(_TAG_RE.sub(" ", raw))
    text = re.sub(r"[ \t\r]+", " ", text)
    start = text.find("正文")
    if start >= 0:
        end = text.find("关于我们", start)
        seg = text[start + 2: end if end > start else start + 15000]
    else:
        footer = text.find("关于我们")
        seg = text[:footer] if footer > 200 else text[:10000]
    return seg.strip() or None


@register
class ChdtpAdapter(SiteAdapter):
    meta = SiteMeta(name="chdtp", display_name="华电集团电商",
                    base_url=_BASE, node="local",
                    notice_types=["招标公告", "非招标公告"],
                    timeout_s=420,
                    min_rows=10)   # 三个静态列表帧各 10 条

    def __init__(self, config: dict | None = None):
        self.headless = bool((config or {}).get("headless", True))

    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        items: list[NoticeItem] = []
        blocked = 0
        async with LocalBrowser(headless=self.headless) as lb:
            page = await lb.new_page()
            try:
                await page.goto(_ENTRY, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                try:
                    await page.execute_script("window.stop()")
                except Exception:
                    pass
            # 确定性等待(SITE-11、FR-15):不再固定等 6 秒,而是等三个列表帧都出现为止——
            # 至少等 3 秒让瑞数挑战完成,最多等 20 秒
            started = time.monotonic()
            while True:
                await page.wait_for_timeout(500)
                elapsed = time.monotonic() - started
                found = {marker for frame in page.frames for _, marker in _LIST_FRAMES
                         if marker in (frame.url or "")}
                if len(found) == len(_LIST_FRAMES) and elapsed >= 3:
                    break
                if elapsed >= 20:
                    log.warning("华电列表帧未在 20 秒内全部出现(已有 %d/%d),按现有帧继续",
                                len(found), len(_LIST_FRAMES))
                    StopNote(ctx, "列表帧").set(
                        f"请求失败(列表帧未全部出现 {len(found)}/{len(_LIST_FRAMES)})").finish(False, 0)
                    break

            # 配方 1(同源帧采集):浏览器自载的静态列表帧必然通过瑞数;收 frame 的 contentDocument HTML
            html_by_marker: dict[str, str] = {}
            for frame in page.frames:
                url = frame.url or ""
                for _, marker in _LIST_FRAMES:
                    if marker in url and marker not in html_by_marker:
                        try:
                            html_by_marker[marker] = await frame.content()
                        except Exception as e:
                            log.debug("frame.content 失败(%s): %s", marker, e)

            # 兜底:帧缺失时页面上下文 fetch(会话内静态页通常可取,偶发挑战)
            fetch_js = "async (u) => { try { const r = await fetch(u); return await r.text(); } catch (e) { return null; } }"
            for _, marker in _LIST_FRAMES:
                if marker not in html_by_marker:
                    html = await page.evaluate(fetch_js, _BASE + marker)
                    if html and "_$luasec" not in html[:2000]:
                        html_by_marker[marker] = html

            for notice_type, marker in _LIST_FRAMES:
                html = html_by_marker.get(marker)
                if not html:
                    blocked += 1
                    log.warning("%s 静态列表帧未取得(%s)", notice_type, marker)
                    continue
                rows = parse_list_rows(html)
                log.info("%s 静态列表 %s: %d 条", notice_type, marker, len(rows))
                for title, date_str, path in rows:
                    pub = date_str or None
                    if not pub:
                        pm = _RE_PATH_DATE.search(path)   # 配方 3:路径日期兜底
                        if pm:
                            pub = f"{pm.group(1)}-{int(pm.group(2)):02d}-{int(pm.group(3)):02d}"
                    items.append(NoticeItem(
                        site=self.meta.name, notice_type=notice_type,
                        native_id=path,                    # /staticPage/ 路径即稳定 ID(SITE-G2)
                        title=title, url=f"{_BASE}/staticPage/{path}",
                        pub_date=norm_date(pub), channel="静态帧",
                    ))

            # 去重(两个非招标静态列表间可能重复)
            uniq: dict[str, NoticeItem] = {}
            for it in items:
                uniq.setdefault(it.native_id or it.title, it)
            items = list(uniq.values())

            # 详情富化:页面上下文 fetch(会话内直链静态页,2026-12-10 实测无挑战)
            for it in items:
                body = await page.evaluate(fetch_js, it.url)
                if not body or "_$luasec" in body[:2000]:
                    continue   # 详情失败:条目照常入库,deadline 缺失;正文穿透由引擎下轮重试(RR-06)
                text = extract_body_text(body)
                if text:
                    it.content = text[:20000]
                it.deadline = detail_deadline(body)
                await page.wait_for_timeout(1200)   # 礼貌间隔(01 §3)

        if blocked == len(_LIST_FRAMES):
            raise RuntimeError("华电三个静态列表未取得(疑似会话未建立/反爬升级),按 blocked 上报")
        if blocked:
            # 只缺一两个时也必须上报:缺的类目整轮漏采,不说的话站点状态仍是 ok
            StopNote(ctx, "列表帧").set(f"请求失败({blocked}/{len(_LIST_FRAMES)} 个列表帧未取得)").finish(False, 0)
        for it in items:
            yield it

    async def scrape_detail(self, ctx, url: str) -> str | None:
        """独立会话兜底(引擎穿透路径;常规已在 scrape_list 富化 content)。"""
        async with LocalBrowser(headless=self.headless) as lb:
            page = await lb.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(1500)
                text = await page.evaluate("() => document.body ? document.body.innerText : ''")
                return extract_body_text(text)
            except Exception as e:
                log.warning("详情打开失败(%s): %s", url, e)
                return None
