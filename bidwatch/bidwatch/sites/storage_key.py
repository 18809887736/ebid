"""dedup 键生成(DATA-04/SITE-G2):站点+类型+站点内 ID;无 ID 用 sha256(规范标题+发布日期)。

独立小模块避免 base↔engine 循环导入。
"""

from __future__ import annotations

import hashlib


def make_key(site: str, notice_type: str, native_id: str | None,
             title: str = "", pub_date: str = "") -> str:
    if native_id:
        return f"{site}|{notice_type}|{native_id}"
    normalized = "".join(str(title).split()) + "|" + str(pub_date or "")
    return f"{site}|{notice_type}|sha256:{hashlib.sha256(normalized.encode()).hexdigest()[:16]}"
