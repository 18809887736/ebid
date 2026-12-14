"""适配器契约(SITE-G1/G8/G9,设计稿 §5.1)。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator


@dataclass(frozen=True)
class SiteMeta:
    name: str                       # 代号,同 docs/requirements/03
    display_name: str
    base_url: str
    node: str = "local"             # http | local | ego | ssh_linux(http=纯 HTTP 无浏览器)
    notice_types: list[str] = field(default_factory=list)   # 招标公告/非招标公告/变更公告…
    enabled: bool = False           # 与 config.yaml 双向核对,config 优先(FR-08)
    rate_limit: float = 2.0         # 秒,请求间随机 ±1s(01 §3:2–5 秒,http.py 全局节流)
    timeout_s: int = 240            # FR-14
    requires_login: bool = False    # 一期全 False;登录站过 D-08 决策门才做
    # 详情能读到什么:full=有正文;metadata=只有标题与元信息(正文在须登录的附件里,如国网);
    # none=没有详情通道(只靠站内搜索,如大唐门户)。决定「标题只含概括词」的公告在正文读不到时怎么处理(G-01)
    body_access: str = "full"
    # 该站公告链接可能出现的其他主机(NFR-17 链接白名单);默认只放行入口主机
    extra_hosts: tuple[str, ...] = ()
    # 请求成功却一条都解析不到时的判断依据:正常时该站每次至少能取到多少条。
    # 低于它说明很可能不是「没有公告」,而是页面改版或被拦截(RR-08);0 表示不做这个判断(如逐词搜索可能真的没有结果)
    min_rows: int = 0
    supports_time_query: bool = False  # SITE-05:支持发布时间窗查询的站才按窗口取数


@dataclass
class NoticeItem:
    """统一公告契约(04 DATA-01/25)。适配器只产出本结构,匹配/去重在引擎。"""

    site: str
    notice_type: str
    native_id: str | None
    title: str
    url: str
    pub_date: str | None = None         # YYYY-MM-DD
    deadline: str | None = None         # 一级字段(DATA-25),ISO 或空
    search_hit: bool = False            # FR-20:来自站内关键词搜索
    purchaser: str | None = None
    project_no: str | None = None      # 项目/招标编号(DATA-02 扩展字段)
    channel: str | None = None        # 采集通道,如「列表页」「站内搜索」「静态帧」(DATA-02 扩展字段)
    content: str | None = None          # 适配器若自带正文(如接口直出)则填,引擎免二次穿透

    def dedup_key(self) -> str:
        from .storage_key import make_key
        return make_key(self.site, self.notice_type, self.native_id, self.title, self.pub_date or "")


class SiteAdapter(ABC):
    meta: SiteMeta

    # SITE-G8:注册 API 响应拦截模式,DOM 解析作降级
    api_patterns: list[str] = []

    @abstractmethod
    async def scrape_list(self, ctx, window) -> AsyncIterator[NoticeItem]:
        """产出统一契约公告;适配器内不做关键词匹配(FR-09)。window 见 windows.Window。"""

    @abstractmethod
    async def scrape_detail(self, ctx, url: str) -> str | None:
        """详情正文,供批次穿透(FR-19);失败返回 None(不进负缓存,RR-06),由引擎下一轮重试。"""


class StopNote:
    """翻页停止原因的记录与回报(FR-16、DATA-03)。每个类目一个。

    用法:循环里各处 break 之前 set(...);循环结束后 finish(最后一页是否满页, 页上限)——
    没设置过原因时按最后一页满不满推断成「翻完」或「页数上限(N)」。引擎把它记进 site_runs.stop_reason,
    并在「到达页数上限且可能漏采」或「请求失败」时把该标本轮标成 partial。
    """

    def __init__(self, ctx, label: str):
        self._report = (ctx or {}).get("note_stop")
        self.label = label
        self.reason: str | None = None

    def set(self, reason: str) -> "StopNote":
        self.reason = reason
        return self   # 返回 self,支持 StopNote(ctx, label).set(...).finish(...) 的链式写法

    def finish(self, last_page_full: bool, max_pages: int) -> str:
        if self.reason is None:
            self.reason = f"页数上限({max_pages})" if last_page_full else "翻完"
        if self._report:
            self._report(f"{self.label}:{self.reason}")
        return self.reason
