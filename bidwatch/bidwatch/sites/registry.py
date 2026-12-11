"""站点注册表。未实现的站点必须显式报错,严禁静默返回空列表(FR-10)——空列表是判断站点改版的依据。

适配器模块经 @register 自注册;本模块**不反向导入**适配器(避免 sgcc_etp→sgcc_ecp 循环),
由 auto_discover() 逐个惰性导入(引擎/doctor/selftest 入口处调用)。
"""

from __future__ import annotations

from .base import SiteAdapter

# 模块名 → 站点代号(其余模块与站点代号同名)
_MODULE_OF_SITE = {"sgcc": "sgcc_ecp"}
_MODULES = ("cdt_portal", "chdtp", "chng", "chnenergy", "cweme", "neep", "sgcc_ecp", "sgcc_etp")


class SiteNotImplemented(LookupError):
    """适配器未实现即配置启用时的显式错误(FR-10)。"""


_REGISTRY: dict[str, type[SiteAdapter]] = {}
_IMPORT_ERRORS: dict[str, str] = {}


def register(cls: type[SiteAdapter]) -> type[SiteAdapter]:
    _REGISTRY[cls.meta.name] = cls
    return cls


def auto_discover() -> None:
    """逐个导入适配器模块。

    单个模块导入失败(例如改适配器时写坏了语法)只让该站不可用,其余站点照常(FR-11):
    一次失败不能让整轮巡检都起不来。失败的模块记在 IMPORT_ERRORS,每次重新发现时重试,
    修好后下一轮即恢复;doctor 会把导入失败报出来。
    """
    import importlib
    _IMPORT_ERRORS.clear()
    for name in _MODULES:
        try:
            importlib.import_module(f".{name}", package=__package__)
        except Exception as e:   # SyntaxError、ImportError、模块顶层的任何异常
            _IMPORT_ERRORS[name] = f"{type(e).__name__}: {e}"


def import_errors() -> dict[str, str]:
    return dict(_IMPORT_ERRORS)


def get_adapter(name: str) -> type[SiteAdapter]:
    try:
        return _REGISTRY[name]
    except KeyError:
        module = _MODULE_OF_SITE.get(name, name)
        detail = f"适配器模块 {module} 导入失败:{_IMPORT_ERRORS[module]}" if module in _IMPORT_ERRORS \
            else "适配器未实现;如为二期站点,保持 enabled=false"
        raise SiteNotImplemented(f"站点 {name!r} 的{detail}(禁止静默跳过,FR-10)") from None


def list_adapters() -> dict[str, type[SiteAdapter]]:
    return dict(_REGISTRY)
