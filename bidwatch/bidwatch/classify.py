"""反爬页分类(SITE-G7/RR-08)与导航噪音过滤。

分类口径:返回 None=正常页;(kind, reason)=异常页,kind ∈
  blocked(验证/滑块/拒绝访问——永不算真空窗) / site_error / empty_page / login_required。
噪音过滤移植 BidMonitor is_notice_noise 的思路,按我们的词库与站点调整(会员/维护/导航类标题)。
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_BLOCKED_SIGNS = [
    "访问频繁", "过于频繁", "请求过于频繁", "访问被拒绝", "请求已被阻断", "access denied", "403 forbidden",
    "人机验证", "安全验证", "滑动验证", "访问验证", "请按住滑块", "请完成验证", "请输入验证码",
    "非法请求", "纳入黑名单", "不允许访问本网站", "verify you are human", "just a moment",
    "checking your browser", "_$luasec",   # 瑞数动态保护 bootstrap 标志(2026-12-10 华电实测样本)
]


def classify_page(title: str, text: str, url: str = "") -> tuple[str, str] | None:
    """对已渲染页面文本做分类(SITE-G7)。text 为去脚本后的可见文本,调用方保证。

    例外:_$luasec 是瑞数动态保护 bootstrap 的独有标志,原始源码里出现即 blocked(无论长度)。
    """
    title = (title or "").strip()
    low = (text or "").lower()
    if "_$luasec" in low:
        return "blocked", "瑞数动态保护 bootstrap,未通过挑战"
    if title in ("401", "403", "405", "429"):
        return "blocked", f"站点返回访问限制页(HTTP {title}),未取得公告"
    if any(s in (title or "").lower() for s in _BLOCKED_SIGNS) or (
            len(text) < 2000 and any(s in low for s in _BLOCKED_SIGNS)):
        return "blocked", "页面要求验证或拒绝访问;需要人工确认,未作为正常空结果"
    if any(s in (title or "").lower() for s in [
            "404 not found", "500 internal server", "502 bad gateway", "503 service",
            "welcome to nginx", "privacy error", "页面不存在"]):
        return "site_error", title
    if not (text or "").strip():
        return "empty_page", "站点返回空页面,未取得公告"
    parsed = urlsplit(url or "")
    if ("登录" in title or "sign in" in (title or "").lower()) and len(text) < 500:
        return "login_required", "该入口为登录页面,无法匿名获取公告"
    return None


_NOISE_TITLE_RE = re.compile(
    r"会员(?:续费|续签|充值|权益|注册|服务)|加入.{0,20}会员|注册会员|用户服务协议|操作手册|用户指南"
    r"|软件下载|平台登录|平台入口|寻源询价系统"
    r"|(?:平台|网站|系统)(?:临时)?(?:升级)?维护(?:完成)?(?:的)?(?:公告|通知)|平台临时升级维护"
    r"|平台.{0,20}(?:收费细则|缴费公告|收费公告)|数字证书.{0,15}(?:收费细则|办理指南|办理流程)"
    r"|(?:平台|系统).{0,10}(?:正式)?上线(?:的)?(?:通知|公告)"
    r"|采购从业人员.{0,15}注册|招标人代表注册|专家入驻"
)


def is_notice_noise(title: str, url: str = "") -> bool:
    """站点导航/会员/维护类内容,不是公告(SITE-G6:解析异常跳过并记录)。"""
    t = re.sub(r"\s+", "", str(title or ""))
    if not t:
        return True
    if _NOISE_TITLE_RE.search(t):
        return True
    parsed = urlsplit(url or "")
    path = (parsed.path or "").lower()
    if re.search(r"/(?:login|register|signup|specialist|downtools)(?:[/.]|$)", path):
        return True
    return False
