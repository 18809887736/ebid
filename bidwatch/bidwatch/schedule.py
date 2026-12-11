"""任务计划注册(RR-04/D-19,设计稿 §3.1):巡检任务 + 每小时看门狗,错过后系统补跑,不依赖 Docker Desktop。

- 巡检时刻与槽位名来自 config.schedule.runs(与引擎 run-scheduled 同源),任务名含时刻(ebid-round-HHMM)。
- 用 PowerShell Register-ScheduledTask(可设 StartWhenAvailable,schtasks 命令行设不了)。
- install_tasks(dry_run=True) 只打印命令不执行;--apply 真实注册,并清理配置改时后遗留的旧巡检任务。
- 默认运行主体=当前登录用户(7×24 待机已登录的既定前提,toast/ego 需要桌面会话)。
"""

from __future__ import annotations

import re
import subprocess
import sys

from . import paths

TASK_PREFIX = "ebid"
DEFAULT_RUNS = ["08:30", "14:30"]
_DEFAULT_SLOT_NAMES = ["morning", "afternoon"]
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_ROUND_NAME_RE = re.compile(rf"^{TASK_PREFIX}-round-\d{{4}}$")


def schedule_runs() -> list[str]:
    """巡检时刻来自 config.schedule.runs(RR-04:调度与配置同一来源);读不到时退回缺省值。"""
    try:
        from .config import load_config
        runs = [str(t) for t in load_config(paths.CONFIG_PATH).schedule_runs]
        if runs and all(_TIME_RE.match(t) for t in runs):
            return runs
    except Exception:
        pass
    return list(DEFAULT_RUNS)


def slot_names(runs: list[str]) -> list[str]:
    """槽位名按顺序固定(morning/afternoon/s3…);任务参数与 run-scheduled 共用同一套名字。"""
    return [_DEFAULT_SLOT_NAMES[i] if i < len(_DEFAULT_SLOT_NAMES) else f"s{i + 1}"
            for i in range(len(runs))]


def task_definitions(runs: list[str] | None = None) -> list[dict]:
    """任务定义:巡检任务按 config.schedule.runs 逐个生成,外加每小时看门狗。"""
    runs = runs or schedule_runs()
    tasks = [
        {"name": f"{TASK_PREFIX}-round-{hm.replace(':', '')}", "time": hm,
         "args": f"run --slot {slot}", "limit_hours": 2, "kind": "round"}
        for hm, slot in zip(runs, slot_names(runs))
    ]
    tasks.append({"name": f"{TASK_PREFIX}-watchdog", "hourly": True, "args": "watchdog",
                  "limit_hours": 1, "kind": "watchdog"})
    return tasks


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


def _ps(cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                          capture_output=True, text=True, timeout=60)


def install_tasks(dry_run: bool = True) -> int:
    tasks = task_definitions()
    for t in tasks:
        ps = build_ps(t)
        if dry_run:
            print(f"[dry-run] {t['name']}:")
            print("  powershell -NoProfile -Command \"" + ps.replace('"', '`"') + '"')
        else:
            proc = _ps(ps)
            ok = proc.returncode == 0
            print(f"[{'OK' if ok else 'FAIL'}] {t['name']}" + ("" if ok else f": {proc.stderr.strip()[:200]}"))
            if not ok:
                return 2
    if dry_run:
        print("以上为将执行的注册命令;真实注册: python -m bidwatch install-tasks --apply")
        return 0
    # 配置改了巡检时刻后,旧时刻的巡检任务会残留(名字含旧时刻):清理不在当前定义里的巡检任务
    keep = "','".join(t["name"] for t in tasks if t.get("kind") == "round")
    stale = _ps(f"$keep = @('{keep}'); Get-ScheduledTask -TaskName '{TASK_PREFIX}-round-*' "
                f"-ErrorAction SilentlyContinue | Where-Object {{ $_.TaskName -match '{_ROUND_NAME_RE.pattern}' "
                f"-and $keep -notcontains $_.TaskName }} | Unregister-ScheduledTask -Confirm:$false")
    if stale.returncode != 0 and "No MSFT_ScheduledTask" not in (stale.stderr or ""):
        print(f"[WARN] 旧巡检任务清理未确认: {stale.stderr.strip()[:160]}")
    print(f"{len(tasks)} 个计划任务已注册/更新(StartWhenAvailable 错过补跑已启用;巡检时刻取自 config.schedule.runs)")
    return 0


def remove_tasks() -> int:
    names = [t["name"] for t in task_definitions()]
    proc = _ps(f"Get-ScheduledTask -TaskName '{TASK_PREFIX}-*' -ErrorAction SilentlyContinue "
               f"| Unregister-ScheduledTask -Confirm:$false")
    print(("[OK] " if proc.returncode == 0 else "[SKIP/FAIL] ") + f"移除 {TASK_PREFIX}-* 任务({', '.join(names)})")
    return 0


def verify_tasks() -> tuple[bool, list[str]]:
    """doctor 用(RR-04):任务存在、动作参数一致、巡检任务的触发时刻与配置一致。"""
    ok = True
    lines: list[str] = []
    for t in task_definitions():
        ps = (f"$t = Get-ScheduledTask -TaskName '{t['name']}' -ErrorAction SilentlyContinue; "
              f"if ($t) {{ Write-Output ($t.Actions[0].Arguments + '|' + $t.Triggers[0].StartBoundary) }} "
              f"else {{ Write-Output 'MISSING' }}")
        out = (_ps(ps).stdout or "").strip()
        if not out or out == "MISSING":
            ok = False
            lines.append(f"{t['name']}: 未注册")
            continue
        args_part, _, boundary = out.partition("|")
        if t["args"].split()[0] not in args_part or (t.get("kind") == "round" and t["args"].split()[-1] not in args_part):
            ok = False
            lines.append(f"{t['name']}: 已注册,但动作参数不一致(install-tasks --apply 可更新)")
            continue
        if t.get("kind") == "round" and f"T{t['time']}" not in boundary:
            ok = False
            lines.append(f"{t['name']}: 触发时刻与配置不一致(任务 {boundary},配置 {t['time']};install-tasks --apply 可更新)")
            continue
        lines.append(f"{t['name']}: 已注册" + (f",触发 {t['time']}" if t.get("kind") == "round" else ",每小时"))
    return ok, lines
