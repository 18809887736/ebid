"""公告内容安全处理(NFR-16、NFR-17、NFR-19,红线):公告内容一律视为不可信数据。

- 文本:去控制字符、双向控制符与零宽字符,折叠空白,限长。
- 链接:只允许 http/https,主机必须在该站白名单内(入口主机 + 适配器声明的额外主机),
  且不得是本机或内网地址。不合格的链接回退为该站入口页。
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

# C0 控制字符(保留 \t \n \r)、DEL 与 C1、零宽字符、双向控制符、BOM
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​-‏‪-‮⁠-⁤﻿]")

TITLE_MAX = 300


def clean_text(value, max_len: int = TITLE_MAX) -> str:
    """标题等单行文本:去不可见控制字符,折叠空白,限长。"""
    s = _CTRL_RE.sub("", "" if value is None else str(value))
    return re.sub(r"\s+", " ", s).strip()[:max_len]


def clean_block(value, max_len: int = 20000) -> str:
    """正文:去不可见控制字符,规范空白(保留换行),限长。"""
    s = _CTRL_RE.sub("", "" if value is None else str(value))
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()[:max_len]


def is_private_host(host: str) -> bool:
    """本机、内网、链路本地等地址——生产白名单不得包含(NFR-17)。"""
    h = (host or "").strip().lower().strip("[]")
    if h in ("localhost", "::1", "0000:0000:0000:0000:0000:0000:0000:0001") or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved
            or ip.is_unspecified or ip.is_multicast)


def allowed_hosts(base_url: str, extra_hosts=()) -> set[str]:
    """入口地址与额外主机里的主机名集合;额外主机可以直接写主机名。"""
    hosts = set()
    if isinstance(extra_hosts, str):
        # 单个主机误写成 ("host")(少了逗号就是字符串)时会被逐字符拆开、白名单形同虚设——按一个主机处理
        extra_hosts = (extra_hosts,)
    for candidate in (base_url, *(extra_hosts or ())):
        text = str(candidate or "").strip()
        if "://" not in text:
            host = text.split("/", 1)[0] or None
        else:
            try:
                host = urlsplit(text).hostname
            except ValueError:
                host = None
        if host and not is_private_host(host):
            hosts.add(host.lower())
    return hosts


def url_allowed(url, base_url: str, extra_hosts=()) -> bool:
    """链接是否可放行:协议为 http/https,主机在该站白名单内,且不是本机或内网地址。"""
    try:
        parts = urlsplit(str(url or ""))
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host:
        return False
    if is_private_host(host):
        return False
    return host.lower() in allowed_hosts(base_url, extra_hosts)
