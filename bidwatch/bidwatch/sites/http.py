"""HTTP 公共助手:礼貌 GET(01 §3:远低于人工浏览,请求间随机 2–5 秒)。"""

from __future__ import annotations

import logging
import random
import time

import requests

log = logging.getLogger("bidwatch.http")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_last_request_at: float = 0.0


def polite_sleep() -> None:
    """全局节流:任意两次出站请求间隔 ≥2s、目标 ~3.5s 均值(01 §3)。"""
    global _last_request_at
    wait = random.uniform(2.0, 5.0) - (time.monotonic() - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def http_get(session: requests.Session, url: str, *, timeout: int = 30, **kw) -> requests.Response:
    polite_sleep()
    resp = session.get(url, timeout=timeout, headers={"User-Agent": _UA}, **kw)
    log.debug("GET %s -> %s (%s B)", url, resp.status_code, len(resp.content or b""))
    return resp


def http_post(session: requests.Session, url: str, *, timeout: int = 30, **kw) -> requests.Response:
    polite_sleep()
    resp = session.post(url, timeout=timeout, headers={"User-Agent": _UA}, **kw)
    log.debug("POST %s -> %s (%s B)", url, resp.status_code, len(resp.content or b""))
    return resp


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    return s
