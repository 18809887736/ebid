"""任务计划注册(RR-04/D-19,设计稿 §3.1):3 个计划任务,错过后系统补跑,不依赖 Docker Desktop。

用 PowerShell Register-ScheduledTask(可设 StartWhenAvailable,schtasks 命令行设不了)。
install_tasks(dry_run=True) 只打印命令不执行——真实注册属于上线日步骤(设计稿 §14)。
默认运行主体=当前登录用户(7×24 待机已登录的既定前提,toast/ego 需要 桌面会话)。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from . import paths

TASK_PREFIX = "ebid"


def task_definitions() -> list[dict]:
    """任务定义:名称、触发、程序参数。时间来自 config 由调用方传入更佳,但 P3 简化为固定三个(§3.1)。"""
    python = sys.executable
    workdir = str(paths.PACKAGE_ROOT)
    return [
        {"name": f"{TASK_PREFIX}-round-0830", "time": "08:30", "args": "run --slot morning",
         "limit_hours": 2},
        {"name": f"{TASK_PREFIX}-round-1430", "time": "14:30", "args": "run --slot afternoon",
         "limit_hours": 2},
        {"name": f"{TASK_PREFIX}-watchdog", "hourly": True, "args": "watchdog",
         "limit_hours": 1},
    ]


def build_ps(task: dict) -> str:
    """单个任务的 PS 命令(Register-ScheduledTask,-Force 覆盖更新)。"""
    python = sys.executable
    workdir = str(paths.PACKAGE_ROOT)
    limit = f"-ExecutionTimeLimit (New-TimeSpan -Hours {task['limit_hours']})"
    if task.get("hourly"):
        trigger = ("$t = New-ScheduledTaskTrigger -Once -At (Get-Date); "
                   "$t.RepetitionInterval = (New-TimeSpan -Hours 1); "
                   "$t.RepetitionDuration = (New-TimeSpan -Days 3650);")
    else:
        trigger = f"$t = New-ScheduledTaskTrigger -Daily -At '{task['time']}';"
    return (
        f"{trigger} "
        f"$a = New-ScheduledTaskAction -Execute '{python}' -Argument '-m bidwatch {task['args']}' "
        f"-WorkingDirectory '{workdir}'; "
        f"$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun "
        f"-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries {limit}; "
        f"Register-ScheduledTask -TaskName '{task['name']}' -Action $a -Trigger $t -Settings $s -Force | Out-Null"
    )


def install_tasks(dry_run: bool = True) -> int:
    tasks = task_definitions()
    for t in tasks:
        ps = build_ps(t)
        if dry_run:
            print(f"[dry-run] {t['name']}:")
            print("  powershell -NoProfile -Command \"" + ps.replace('"', '`"') + '"')
        else:
            proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                                  capture_output=True, text=True, timeout=60)
            ok = proc.returncode == 0
            print(f"[{'OK' if ok else 'FAIL'}] {t['name']}" + ("" if ok else f": {proc.stderr.strip()[:200]}"))
            if not ok:
                return 2
    if dry_run:
        print("以上为将执行的注册命令;真实注册: python -m bidwatch install-tasks --apply(上线日执行,设计稿 §14)")
    else:
        print("3 个计划任务已注册/更新(StartWhenAvailable 错过补跑已启用)")
    return 0


def remove_tasks() -> int:
    for t in task_definitions():
        ps = f"Unregister-ScheduledTask -TaskName '{t['name']}' -Confirm:$false"
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                              capture_output=True, text=True, timeout=60)
        print(f"[{'OK' if proc.returncode == 0 else 'SKIP/FAIL'}] 移除 {t['name']}")
    return 0


def verify_tasks() -> tuple[bool, list[str]]:
    """doctor 用:任务存在且动作包含预期参数?(RR-04 调度一致性自检)"""
    ok = True
    lines: list[str] = []
    for t in task_definitions():
        ps = f"(Get-ScheduledTask -TaskName '{t['name']}' -ErrorAction SilentlyContinue)"
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0 or "TaskName" not in proc.stdout and t["name"] not in proc.stdout:
            ok = False
            lines.append(f"{t['name']}: 未注册")
            continue
        detail = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-ScheduledTask -TaskName '{t['name']}').Actions | ForEach-Object {{ $_.Arguments }}"],
            capture_output=True, text=True, timeout=60)
        args_found = t["args"].split()[0] in (detail.stdout or "")
        ok = ok and args_found
        lines.append(f"{t['name']}: 已注册" + ("" if args_found else ",动作参数不一致"))
    return ok, lines
