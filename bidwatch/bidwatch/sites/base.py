"""适配器契约(SITE-G1/G8/G9,设计稿 §5.1)。P0 定契约,P1 填实现。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator


@dataclass(frozen=True)
class SiteMeta:
    name: str                       # 代号,同 docs/requirements/03
    display_name: str
    base_url: str
    node: str = "local"             # local | ego | ssh_linux
    notice_types: list[str] = field(default_factory=list)   # 招标公告/非招标公告/变更公告…
    enabled: bool = False           # 与 config.yaml 双向核对,config 优先(FR-08)
    rate_limit: float = 2.0         # 秒,请求间随机 ±1s(01 §3:2–5 秒)
    timeout_s: int = 240            # FR-14
    requires_login: bool = False    # 一期全 False;登录站过 D-08 决策门才做


class SiteAdapter(ABC):
    meta: SiteMeta

    # SITE-G8:注册 API 响应拦截模式,DOM 解析作降级
    api_patterns: list[str] = []

    @abstractmethod
    async def scrape_list(self, ctx, window) -> AsyncIterator[dict]:
        """产出统一字段公告(04 DATA-01/25 契约);适配器内不做关键词匹配(FR-09)。"""

    @abstractmethod
    async def scrape_detail(self, ctx, url: str) -> str | None:
        """详情正文,供批次穿透(FR-19);失败返回 None,不进负缓存(RR-06)。"""
