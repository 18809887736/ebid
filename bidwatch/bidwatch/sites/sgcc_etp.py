"""国网电工交易专区(SITE-14)。继承 ECP2.0 换域名;enabled=false,实测通过后启用(D-18)。

参考 C:/work/github/Bidding/src/bidding/adapters/sgcc_etp.py(26 行同法)。
"""

from __future__ import annotations

from .base import SiteMeta
from .sgcc_ecp import SgccEcpAdapter


class SgccEtpAdapter(SgccEcpAdapter):
    meta = SiteMeta(name="sgcc_etp", display_name="国网电工交易专区",
                    base_url="https://sgccetp.com.cn",
                    notice_types=["招标公告"])
