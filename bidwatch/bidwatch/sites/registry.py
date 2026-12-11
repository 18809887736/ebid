"""站点注册表。未实现的站点必须显式报错,严禁静默返回空列表(FR-10)——空列表是判断站点改版的依据。

适配器模块经 @register 自注册;本模块**不反向导入**适配器(避免 sgcc_etp→sgcc_ecp 循环),
由 auto_discover() 按依赖顺序惰性导入(引擎/doctor/selftest 入口处调用)。
"""

from __future__ import annotations

from .base import SiteAdapter


class SiteNotImplemented(LookupError):
    """适配器未实现即配置启用时的显式错误(FR-10)。"""


_REGISTRY: dict[str, type[SiteAdapter]] = {}


def register(cls: type[SiteAdapter]) -> type[SiteAdapter]:
    _REGISTRY[cls.meta.name] = cls
    return cls


def auto_discover() -> None:
    """按依赖顺序导入全部适配器模块(sgcc_etp 依赖 sgcc_ecp,必须在它之后)。"""
    from . import cdt_portal, chdtp, chng, chnenergy, cweme, neep, sgcc_ecp, sgcc_etp  # noqa: F401


def get_adapter(name: str) -> type[SiteAdapter]:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise SiteNotImplemented(
            f"站点 {name!r} 的适配器未实现;禁止静默跳过(FR-10)。如为二期站点,保持 enabled=false。"
        ) from None


def list_adapters() -> dict[str, type[SiteAdapter]]:
    return dict(_REGISTRY)
