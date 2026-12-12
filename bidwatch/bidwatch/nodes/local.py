"""local 节点(设计稿 §4):Playwright Chromium + 手写反爬特征处理(A7)。

每次 async with 一个独立会话(必须在单个事件循环内用完即关——引擎每站一次 asyncio.run)。
特征处理:显式 Chrome UA(去 HeadlessChrome)、navigator.webdriver=undefined、
--disable-blink-features=AutomationControlled。不引第三方 stealth 库(A7)。
"""

from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger("bidwatch.nodes.local")

_STEALTH_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_WEBDRIVER_PATCH = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"


class LocalBrowser:
    """单站点单轮的共享浏览器(串行;页面与 context.request 同 Cookie 罐)。"""

    def __init__(self, headless: bool = True, timeout_ms: int = 30000):
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._pw = None
        self._browser = None
        self.context = None

    async def __aenter__(self) -> "LocalBrowser":
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        # channel="chromium" 强制用完整 Chromium 的新无头模式(等价 --headless=new),
        # 不用默认 headless shell——后者更易被瑞数类行为检测识别(BidMonitor 同结论)。
        self._browser = await self._pw.chromium.launch(
            headless=self.headless,
            channel="chromium",
            args=["--disable-blink-features=AutomationControlled"],
        )
        self.context = await self._browser.new_context(
            user_agent=_STEALTH_UA,
            extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9"},
        )
        await self.context.add_init_script(_WEBDRIVER_PATCH)
        self.context.set_default_timeout(self.timeout_ms)
        return self

    async def __aexit__(self, *exc) -> None:
        # 先关浏览器,再停 Playwright 驱动连接(它只有 stop(),没有 close())。
        # 驱动连接不正常结束,进程退出时会打出一串「unclosed transport」警告。
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._browser = self._pw = None
        self.context = None

    async def new_page(self):
        return await self.context.new_page()

    async def fetch_text(self, url: str, timeout_ms: Optional[int] = None) -> str | None:
        """同 Cookie 罐的上下文级 GET(瑞数会话内取 /staticPage/ 静态详情的快速通道)。"""
        try:
            resp = await self.context.request.get(url, timeout=timeout_ms or self.timeout_ms)
            if resp.status != 200:
                log.debug("fetch_text HTTP %s: %s", resp.status, url)
                return None
            return await resp.text()
        except Exception as e:
            log.debug("fetch_text 失败 %s: %s", url, e)
            return None
