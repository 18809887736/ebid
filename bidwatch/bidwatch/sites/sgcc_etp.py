"""国网电工交易专区(SITE-14,D-18:适配器写好但停用,实测通过后启用)。

与 ECP2.0 同平台同构(pengzechen/Bidding 以 26 行继承换域名证实:/portal + /ecpwcmcore/index)。
公开列表 URL 形态未实测(SITE-14),LIST_URL 置 None → 启用时显式报错,不静默空结果(FR-10)。
"""

from __future__ import annotations

from .base import SiteMeta
from .registry import register
from .sgcc_ecp import SgccEcpAdapter


@register
class SgccEtpAdapter(SgccEcpAdapter):
    LIST_URL = None   # SITE-14 实测后填入列表页地址

    meta = SiteMeta(name="sgcc_etp", display_name="国网电工交易专区",
                    base_url="https://sgccetp.com.cn",
                    node="local",
                    notice_types=["招标公告"])

    async def scrape_list(self, ctx, window):
        if not self.LIST_URL:
            raise RuntimeError("sgcc_etp 公开列表 URL 未实测(SITE-14);实测后填 LIST_URL 并把 enabled 置 true")
        async for it in super().scrape_list(ctx, window):
            yield it
