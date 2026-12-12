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
    """跑全部自检并打印;返回退出码(0 全过,2 有 FAIL)。检查清单本身用 collect_checks() 取。"""
    checks = collect_checks(ego_smoke=ego_smoke)
    n_fail = sum(1 for s, _, _ in checks if s == "FAIL")
    n_warn = sum(1 for s, _, _ in checks if s == "WARN")
    print(f"bidwatch doctor v{__version__}")
    for s, name, detail in checks:
        print(f"  [{s}] {name}: {detail}")
    print(f"结论: {n_fail} FAIL / {n_warn} WARN / {len(checks) - n_fail - n_warn} PASS")
    return exitcodes.OK if n_fail == 0 else exitcodes.ALERT


def collect_checks(ego_smoke: bool = False) -> list[tuple[str, str, str]]:
    """跑全部自检项,返回 [(PASS/FAIL/WARN, 名称, 详情)];打印与退出码由 run_doctor 负责。"""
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

    # 依赖版本与 pyproject 的固定值核对(NFR-14):实际装的版本与固定值不一致时,环境已漂移
    try:
        checks.append(_dependency_check())
    except Exception as e:
        checks.append(("FAIL", "依赖版本", f"检查异常: {e}"))

    # 时钟(OPS-05):计划任务靠本机时钟,偏差过大会让轮次整体偏移而无人察觉
    checks.append(_clock_check())

    # 命令入口:在命令行里直接敲 python 是否就是当前解释器(落到微软商店占位程序时命令会静默无效)
    checks.append(_interpreter_check())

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
    # 适配器模块可导入:改坏一个适配器只应影响该站,但要让 doctor 报出来(FR-11)
    try:
        from .sites import registry
        registry.auto_discover()
        errors = registry.import_errors()
        if errors:
            checks.append(("FAIL", "适配器模块", "; ".join(
                f"{m} 导入失败:{e[:140]}" for m, e in errors.items())))
        else:
            checks.append(("PASS", "适配器模块", f"{len(registry.list_adapters())} 个适配器全部可导入"))
    except Exception as e:
        checks.append(("FAIL", "适配器模块", f"检查异常: {e}"))

    # 备份可用性(DATA-21):能列出文件不等于能恢复——只读打开最新备份做完整性检查
    try:
        from .storage import backup as backup_mod
        latest = backup_mod.latest_backup(paths.BACKUP_DIR)
        if latest is None:
            checks.append(("WARN", "备份", "还没有备份文件(首轮巡检后生成)"))
        else:
            counts = backup_mod.verify_backup(latest)
            age = backup_mod.backup_age_days(paths.BACKUP_DIR)
            c = sqlite3.connect(paths.DB_PATH)
            last_err = (c.execute("SELECT value FROM kv WHERE key='last_backup_error'").fetchone() or [""])[0]
            c.close()
            if age > backup_mod.MAX_BACKUP_AGE_DAYS:
                checks.append(("FAIL", "备份", f"最新备份是 {age} 天前的({latest.name})"))
            elif last_err:
                checks.append(("FAIL", "备份", f"最近一次备份报错:{last_err[:150]}"))
            else:
                checks.append(("PASS", "备份", f"最新备份 {latest.stem.replace('bidwatch-', '')}:"
                                                f"完整性 ok,{counts['notices']} 条公告"))
    except Exception as e:
        checks.append(("FAIL", "备份", f"最新备份不可用:{str(e)[:160]}"))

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

    return checks


def _dependency_check() -> tuple[str, str, str]:
    """读取 pyproject 里固定为 `==` 的依赖,与实际安装版本逐一核对。"""
    import importlib.metadata as metadata
    import tomllib

    with open(paths.PACKAGE_ROOT / "pyproject.toml", "rb") as f:
        pyproject = tomllib.load(f)
    wanted: dict[str, str] = {}
    for req in pyproject["project"].get("dependencies", []):
        if "==" in req:
            name, _, version = req.partition("==")
            wanted[name.strip()] = version.strip()
    mismatches, seen = [], []
    for name, version in wanted.items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            mismatches.append(f"{name} 未安装(应 {version})")
            continue
        seen.append(f"{name} {installed}")
        if installed != version:
            mismatches.append(f"{name} 实际 {installed},固定值 {version}")
    if mismatches:
        return "FAIL", "依赖版本", "与 pyproject 的固定值不一致: " + "; ".join(mismatches)
    return "PASS", "依赖版本", "与固定值一致: " + ", ".join(seen)


_CLOCK_SOURCES = ("https://www.baidu.com", "https://www.qq.com")
_CLOCK_TOLERANCE_S = 120


def _clock_check() -> tuple[str, str, str]:
    """用网站响应头里的时间校准本机时钟;校不了只提示,不判失败。"""
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    import requests

    for url in _CLOCK_SOURCES:
        try:
            with requests.get(url, timeout=6, stream=True,
                              headers={"User-Agent": "bidwatch-doctor/1.0"}) as resp:
                remote = parsedate_to_datetime(resp.headers["Date"])
        except Exception:
            continue
        skew = abs((datetime.now(timezone.utc) - remote).total_seconds())
        if skew <= _CLOCK_TOLERANCE_S:
            return "PASS", "时钟", f"与网络时间相差 {skew:.0f} 秒"
        return ("FAIL", "时钟", f"本机时间与网络时间相差 {skew / 60:.0f} 分钟,计划任务会跟着偏移;"
                               "请校准系统时间")
    return "WARN", "时钟", "无法校时(网络不可达或对方没有返回时间)"


def _interpreter_check() -> tuple[str, str, str]:
    """命令行里直接敲 python 会落到哪个解释器。

    这台机器的 PATH 里,微软商店的占位程序(WindowsApps\\python.exe)排在 miniconda 之前:直接敲
    `python -m bidwatch ...` 什么也不会执行,看起来像命令成功了却没有效果。所以一律用 `bw`。
    """
    import os
    import subprocess

    try:
        proc = subprocess.run(["cmd", "/c", "where python"], capture_output=True, text=True,
                              errors="replace", timeout=20)
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    except Exception as e:
        return "WARN", "命令入口", f"无法判断命令行里的 python 指向哪里: {str(e)[:80]}"
    if not lines:
        return "WARN", "命令入口", "命令行里找不到 python;请用 bw"
    same = os.path.normcase(os.path.realpath(lines[0])) == os.path.normcase(os.path.realpath(sys.executable))
    if same:
        return "PASS", "命令入口", "命令行里的 python 就是当前解释器;也可以用 bw"
    if "WindowsApps" in lines[0]:
        return ("WARN", "命令入口", "直接敲 python 会落到微软商店的占位程序,不执行任何代码——"
                "请用 bw;或在「设置 → 应用 → 高级应用设置 → 应用执行别名」里关掉 python.exe 与 python3.exe")
    return "WARN", "命令入口", f"命令行里的 python 是另一个解释器({lines[0]});请用 bw"
