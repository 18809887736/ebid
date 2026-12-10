"""站点注册表。未实现的站点必须显式报错,严禁静默返回空列表(FR-10)——空列表是判断站点改版的依据。"""

from __future__ import annotations

from .base import SiteAdapter


class SiteNotImplemented(LookupError):
    """适配器未实现即配置启用时的显式错误(FR-10)。"""


_REGISTRY: dict[str, type[SiteAdapter]] = {}


def register(cls: type[SiteAdapter]) -> type[SiteAdapter]:
    _REGISTRY[cls.meta.name] = cls
    return cls


def get_adapter(name: str) -> type[SiteAdapter]:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise SiteNotImplemented(
            f"站点 {name!r} 的适配器未实现;禁止静默跳过(FR-10)。如为二期站点,保持 enabled=false。"
        ) from None


def list_adapters() -> dict[str, type[SiteAdapter]]:
    return dict(_REGISTRY)


# 各站点模块在导入时经 @register 自注册。已实现的站注册;chdtp/sgcc 系 P1 第二批实现后再加。
from . import chnenergy, cweme, cdt_portal  # noqa: E402,F401  (底部导入完成自注册)
