"""自检命令(OPS-05,设计稿 §11)。P3 全量:依赖、配置红线、任务计划一致性(RR-04)、
ego 可执行与链接(P-12/RR-11)、凭据在位、库完整性、磁盘;--ego-smoke 真开浏览器冒烟。"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from . import __version__, exitcodes, paths, secrets
from .config import ConfigError, find_credential_violations, load_config

DISK_MIN_GB = 2.0


def run_doctor(ego_smoke: bool = False) -> int:
    checks: list[tuple[str, str, str]] = []   # (PASS/FAIL/WARN, name, detail)
    raw_cfg = {}

    checks.append(("PASS" if sys.version_info >= (3, 12) else "FAIL", "Python 版本",
                   sys.version.split()[0] + ("" if sys.version_info >= (3, 12) else "(需 >=3.12)")))

    try:
        import yaml  # noqa: F401
        checks.append(("PASS", "PyYAML", "已安装"))
    except ImportError:
        checks.append(("FAIL", "PyYAML", "未安装(pip install pyyaml)"))

    try:
        from playwright.async_api import async_playwright  # noqa: F401
        checks.append(("PASS", "Playwright", "已安装"))
    except ImportError:
        checks.append(("FAIL", "Playwright", "未安装(pip install playwright)"))

    cfg = None
    try:
        cfg = load_config(paths.CONFIG_PATH)
        raw_cfg = cfg.raw
        checks.append(("PASS", "配置加载", f"{len(cfg.sites)} 个站点,{len(cfg.enabled_sites())} 个启用"))
        violations = find_credential_violations(raw_cfg)
        checks.append(("PASS" if not violations else "FAIL", "红线:配置无凭据",
                       "通过" if not violations else f"疑似凭据字段: {', '.join(violations)}"))
    except ConfigError as e:
        checks.append(("FAIL", "配置加载", str(e)))

    # 凭据在位(RR-05 前置);config 未配置的渠道不检查(D-22:单通道 QQ)
    import shutil as _sh
    for name in ("smtp_primary", "smtp_secondary"):
        if cfg is not None and getattr(cfg, name, None) is None:
            continue
        has = secrets.load_password(name) is not None
        checks.append(("PASS" if has else "WARN", f"凭据 {name}",
                       "已存(DPAPI)" if has else "未配置——auth set " + name))
    # 实际承担发信的过渡通道:可执行必须可达(任务计划环境无 Volta PATH,须全路径)
    notify_cfg = raw_cfg.get("notify") or {}
    if notify_cfg.get("agently_interim"):
        exe = notify_cfg.get("agently_exe") or "agently-cli"
        if "/" in exe or "\\" in exe:
            exists = Path(exe).exists()
        else:
            exists = bool(_sh.which(exe))
        smtp_ready = any(
            secrets.load_password(n) is not None
            for n in ("smtp_primary", "smtp_secondary")
            if getattr(cfg, n, None) is not None
        ) if cfg is not None else False
        role = "备援(SMTP 已就位)" if smtp_ready else "当前发信通道(SMTP 凭据未配置)"
        checks.append(("PASS" if exists else "FAIL", "agently 过渡通道",
                       f"已启用({role}),可执行 {exe}" if exists else f"找不到可执行 {exe}"))
        if not (notify_cfg.get("agently_receiver") or "").strip():
            checks.append(("FAIL", "agently 收件人", "notify.agently_receiver 为空"))

    try:
        paths.ensure_runtime_dirs()
        with sqlite3.connect(paths.DB_PATH) as conn:
            conn.execute("PRAGMA integrity_check").fetchone()
        checks.append(("PASS", "runtime/库", str(paths.DB_PATH)))
    except Exception as e:
        checks.append(("FAIL", "runtime/库", str(e)))

    # 磁盘
    try:
        import shutil
        free_gb = shutil.disk_usage("C:").free / 1024 ** 3
        checks.append(("PASS" if free_gb >= DISK_MIN_GB else "FAIL", "磁盘余量",
                       f"C: {free_gb:.1f} GB"))
    except Exception as e:
        checks.append(("WARN", "磁盘余量", str(e)))

    # ego(P-12/RR-11)
    ego_exe = ((raw_cfg.get("nodes") or {}).get("ego") or {}).get("exe", "ego-browser")
    if "/" in ego_exe or "\\" in ego_exe:
        exists = Path(ego_exe).exists()
        checks.append(("PASS" if exists else "FAIL", "ego-browser 路径", ego_exe))
    else:
        import shutil as _sh
        found = _sh.which(ego_exe)
        checks.append(("PASS" if found else "WARN", "ego-browser PATH",
                       found or "PATH 里找不到(P-12:active_version_dir 链接可能失效)——建议 config 填全路径"))
    try:
        home = Path.home() / ".local" / "share" / "ego" / "active_version_dir"
        if home.exists():
            checks.append(("PASS", "ego 版本链接", str(home.resolve())))
        else:
            checks.append(("WARN", "ego 版本链接", f"{home} 不存在(P-12 已知问题)"))
    except Exception as e:
        checks.append(("WARN", "ego 版本链接", str(e)))

    # 任务计划一致性(RR-04)
    try:
        from .watchdog import HEARTBEAT_MAX_AGE, heartbeat_age, heartbeat_text
        age = heartbeat_age()
        if age is None or age > HEARTBEAT_MAX_AGE:
            detail = ("看门狗从未运行" if age is None
                      else f"看门狗 {heartbeat_text()}运行过,已超过 {int(HEARTBEAT_MAX_AGE.total_seconds() // 3600)} 小时")
            checks.append(("FAIL", "看门狗心跳", detail + "(计划任务 ebid-watchdog 应每小时触发;install-tasks --apply 可修正)"))
        else:
            checks.append(("PASS", "看门狗心跳", f"{heartbeat_text()}运行过"))
    except Exception as e:
        checks.append(("FAIL", "看门狗心跳", f"检查异常: {e}"))

    try:
        from .schedule import verify_tasks
        ok, results = verify_tasks()
        messages = [m for _, m in results]
        if ok:
            checks.append(("PASS", "任务计划", "; ".join(messages)))
        elif all(m.endswith("未注册") for _, m in results):
            checks.append(("WARN", "任务计划", "; ".join(messages) + "(install-tasks --apply 注册)"))
        else:
            checks.append(("FAIL", "任务计划", "; ".join(messages)))
    except Exception as e:
        checks.append(("FAIL", "任务计划", f"检查异常: {e}"))

    if ego_smoke:
        try:
            from .nodes import ego
            exe = ego_exe if ("/" in ego_exe or "\\" in ego_exe) else "ego-browser"
            r = ego.run_task("cdt_portal", ["AVC"], exe=exe, timeout_s=180)
            checks.append(("PASS" if r.ok else "FAIL", "ego 冒烟(U1)",
                           f"{len(r.rows)} 条" if r.ok else (r.error or "失败")))
        except Exception as e:
            checks.append(("FAIL", "ego 冒烟(U1)", str(e)))

    n_fail = sum(1 for s, _, _ in checks if s == "FAIL")
    n_warn = sum(1 for s, _, _ in checks if s == "WARN")
    print(f"bidwatch doctor v{__version__}")
    for s, name, detail in checks:
        print(f"  [{s}] {name}: {detail}")
    print(f"结论: {n_fail} FAIL / {n_warn} WARN / {len(checks) - n_fail - n_warn} PASS")
    return exitcodes.OK if n_fail == 0 else exitcodes.ALERT
