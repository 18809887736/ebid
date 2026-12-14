"""配置加载与校验(RR-09:配置错误指明字段与位置,不拖垮进程——由调用方决定本轮以退出码 2 结束)。"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
# 红线字段(设计稿 §10):这些键出现在 config.yaml 且非空即违规,由 doctor 断言
CREDENTIAL_KEYS = {"password", "secret", "token", "auth_code", "authorization_code", "api_key"}


# ---------- 按平台取值 ----------
# config.yaml 里任何值都可以写成按平台的映射,例如:
#   exe:
#     windows: "C:\\Program Files\\...\\ego-browser.exe"
#     linux: "/opt/ego/ego-browser"
# 加载时按当前平台取值:先找本平台(windows / linux / darwin),非 Windows 再找 posix,最后找 default;
# 都没有就当这个键没配,代码里的默认值生效(例如按 PATH 找 ego-browser)。普通映射不受影响。
_PLATFORM_KEYS = frozenset({"windows", "linux", "darwin", "posix", "default"})
_MISSING = object()


def current_platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _is_platform_map(value) -> bool:
    return (isinstance(value, dict) and bool(value)
            and all(isinstance(k, str) and k in _PLATFORM_KEYS for k in value))


def resolve_platform_values(obj, platform: str | None = None):
    """返回按平台取值后的新对象(不修改传入的 obj)。"""
    plat = platform or current_platform()
    order = [plat] + ([] if plat == "windows" else ["posix"]) + ["default"]

    def walk(value):
        if _is_platform_map(value):
            value = next((value[k] for k in order if k in value), _MISSING)
            if value is _MISSING:
                return _MISSING
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                r = walk(v)
                if r is not _MISSING:
                    out[k] = r
            return out
        if isinstance(value, list):
            return [r for r in (walk(v) for v in value) if r is not _MISSING]
        return value

    result = walk(obj)
    return {} if result is _MISSING else result


class ConfigError(Exception):
    """带位置信息的配置错误(RR-09)。"""


@dataclass(frozen=True)
class SiteConfig:
    key: str
    name: str
    url: str
    enabled: bool
    node: str = "local"
    gray: bool = False   # 灰度:命中只记录(status=gray)不发信,新站点接入流程 03 §10 第 5 步


@dataclass(frozen=True)
class SmtpConfig:
    provider: str
    host: str
    port: int
    ssl: bool
    sender: str
    receiver: str


@dataclass(frozen=True)
class AppConfig:
    schedule_runs: list[str] = field(default_factory=list)
    pub_date_span_days: int = 30
    include: list[str] = field(default_factory=list)
    batch_penetrate: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    # 站点没有可读正文时(国网),标题只含概括词的公告是否照常通知并标注「正文未获取」(G-01 宁重勿漏)
    notify_when_body_unreadable: bool = True
    sites: dict[str, SiteConfig] = field(default_factory=dict)
    notify_enabled: bool = False
    smtp_primary: SmtpConfig | None = None
    smtp_secondary: SmtpConfig | None = None
    raw: dict = field(default_factory=dict)

    def enabled_sites(self) -> list[SiteConfig]:
        return [s for s in self.sites.values() if s.enabled]


def load_config(path: Path) -> AppConfig:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML 解析失败({path}): {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"配置顶层必须是映射({path})")
    raw = resolve_platform_values(raw)   # 按平台取值(windows / linux / posix / default)

    schedule = raw.get("schedule") or {}
    runs = schedule.get("runs") or []
    if not runs or not isinstance(runs, list):
        raise ConfigError(f"schedule.runs 必须是非空列表({path})")
    for t in runs:
        if not isinstance(t, str) or not _TIME_RE.match(t):
            raise ConfigError(f"schedule.runs 的时间格式应为 HH:MM,得到: {t!r}({path})")

    kw = raw.get("keywords") or {}
    for list_key in ("include", "batch_penetrate", "exclude"):
        value = kw.get(list_key)
        if value is not None and not isinstance(value, list):
            # 写成字符串时会被逐字符拆开(「AVC」→ A / V / C),几乎命中所有标题——必须当场报错(RR-09)
            raise ConfigError(f"keywords.{list_key} 必须是列表(YAML 里每行一个词),得到: {value!r}({path})")
    include = [w for w in (kw.get("include") or []) if str(w).strip()]
    if not include:
        raise ConfigError(f"keywords.include 不能为空({path})")

    span = _int_or_config_error(raw.get("pub_date_span_days", 30), "pub_date_span_days", path)
    if span <= 0:
        raise ConfigError(f"pub_date_span_days 必须为正数,得到: {span}({path})")

    sites_raw = raw.get("sites") or {}
    sites: dict[str, SiteConfig] = {}
    for key, s in sites_raw.items():
        if not isinstance(s, dict) or not s.get("url"):
            raise ConfigError(f"sites.{key} 缺少 url({path})")
        sites[str(key)] = SiteConfig(
            key=str(key),
            name=str(s.get("name") or key),
            url=str(s["url"]),
            enabled=bool(s.get("enabled", False)),
            node=str(s.get("node", "local")),
            gray=bool(s.get("gray", False)),
        )

    notify = raw.get("notify") or {}

    def _smtp(name: str) -> SmtpConfig | None:
        s = notify.get(name)
        if not isinstance(s, dict):
            return None
        return SmtpConfig(
            provider=str(s.get("provider", "")),
            host=str(s.get("host", "")),
            port=_int_or_config_error(s.get("port", 465), f"notify.{name}.port", path),
            ssl=bool(s.get("ssl", True)),
            sender=str(s.get("sender", "")),
            receiver=str(s.get("receiver", "")),
        )

    return AppConfig(
        schedule_runs=[str(t) for t in runs],
        pub_date_span_days=span,
        include=include,
        batch_penetrate=[w for w in (kw.get("batch_penetrate") or []) if str(w).strip()],
        exclude=[w for w in (kw.get("exclude") or []) if str(w).strip()],
        notify_when_body_unreadable=bool(kw.get("notify_when_body_unreadable", True)),
        sites=sites,
        notify_enabled=bool(notify.get("enabled", False)),
        smtp_primary=_smtp("smtp_primary"),
        smtp_secondary=_smtp("smtp_secondary"),
        raw=raw,
    )


def find_credential_violations(raw: dict, prefix: str = "") -> list[str]:
    """红线断言(设计稿 §10):config.yaml 出现非空凭据键即违规。"""
    hits: list[str] = []
    for k, v in (raw or {}).items():
        path = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            hits.extend(find_credential_violations(v, path))
        elif str(k).lower() in CREDENTIAL_KEYS and v not in (None, ""):
            hits.append(path)
    return hits


def _int_or_config_error(value, field: str, path) -> int:
    """数值字段转换失败时报 ConfigError 并指明字段,而不是抛裸 ValueError(RR-09)。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{field} 必须是整数,得到: {value!r}({path})") from None
