"""自检命令(OPS-05,设计稿 §11)。P0:依赖、配置、红线断言、运行时可写;ego/调度一致性在 P3。"""

from __future__ import annotations

import logging
import sqlite3
import sys

from . import __version__, exitcodes, paths
from .config import find_credential_violations, load_config, ConfigError

log = logging.getLogger("bidwatch.doctor")


def run_doctor(ego_smoke: bool = False) -> int:
    checks: list[tuple[str, bool, str]] = []

    checks.append(("Python 版本", sys.version_info >= (3, 12),
                   sys.version.split()[0] + ("" if sys.version_info >= (3, 12) else "(需 >=3.12)")))

    try:
        import yaml  # noqa: F401
        checks.append(("PyYAML", True, "已安装"))
    except ImportError:
        checks.append(("PyYAML", False, "未安装(pip install pyyaml)"))

    try:
        cfg = load_config(paths.CONFIG_PATH)
        checks.append(("配置加载", True, f"{len(cfg.sites)} 个站点,{len(cfg.enabled_sites())} 个启用"))
        violations = find_credential_violations(cfg.raw)
        checks.append(("红线:配置无凭据", not violations,
                       "通过" if not violations else f"发现疑似凭据字段: {', '.join(violations)}"))
    except ConfigError as e:
        checks.append(("配置加载", False, str(e)))
        violations = True
        cfg = None

    try:
        paths.ensure_runtime_dirs()
        with sqlite3.connect(paths.DB_PATH) as conn:
            conn.execute("SELECT 1")
        checks.append(("runtime 可写/库可开", True, str(paths.DB_PATH)))
    except Exception as e:
        checks.append(("runtime 可写/库可开", False, str(e)))

    # TODO(P3): ego-browser 可执行性与 active_version_dir 链接(P-12)、任务计划一致性(RR-04)、
    #           凭据在位(keyring)、磁盘余量、时钟偏移、--ego-smoke 真开浏览器冒烟。

    ok = True
    print(f"bidwatch doctor v{__version__}")
    for name, passed, detail in checks:
        mark = "PASS" if passed else "FAIL"
        ok = ok and passed
        print(f"  [{mark}] {name}: {detail}")
    if ego_smoke:
        print("  [SKIP] ego 冒烟:P3 实现")
    print("结论:", "全部通过" if ok else "存在 FAIL 项")
    return exitcodes.OK if ok else exitcodes.ALERT
