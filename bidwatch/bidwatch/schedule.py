"""任务计划注册(RR-04/D-19,设计稿 §3.1):巡检任务 + 每小时看门狗,错过后系统补跑,不依赖 Docker Desktop。

- 巡检时刻与槽位名来自 config.schedule.runs(与引擎 run-scheduled 同源),任务名含时刻(ebid-round-HHMM)。
- 看门狗不用「按间隔重复」触发器:2026-12-11 实测本机(PowerShell 5.1 / Windows 26100)上,
  给触发器对象赋 Repetition 属性会抛异常;改用参数形式虽能注册,但导出的任务定义里重复时长只有 10 分钟,
  放不进每小时间隔,任务只在注册时运行一次。现在挂 24 个每日触发器(每小时第 7 分钟),
  与巡检任务同一种、已被实际触发验证过的机制。
- 注册与复核的每条 PowerShell 命令都:出错即非零退出;输出按 UTF-8 编解码(解码失败会丢错误信息)。
- install_tasks(dry_run=True) 只打印命令不执行;--apply 真实注册、立即跑一次看门狗写下心跳、当场复核,
  并清理配置改时后遗留的旧巡检任务。
- 默认运行主体=当前登录用户(7×24 待机已登录的既定前提,toast/ego 需要桌面会话)。
"""

from __future__ import annotations

import re
import subprocess
import sys

from . import paths

TASK_PREFIX = "ebid"
DEFAULT_RUNS = ["08:30", "14:30"]
WATCHDOG_MINUTE = 7   # 每小时第 7 分钟:避开整点,也避开两轮巡检(:30)
WATCHDOG_TRIGGER_COUNT = 24
_DEFAULT_SLOT_NAMES = ["morning", "afternoon"]
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_ROUND_NAME_RE = re.compile(rf"^{TASK_PREFIX}-round-\d{{4}}$")
_PS_PREFIX = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "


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
    """单个任务的 PS 命令(Register-ScheduledTask,-Force 覆盖更新)。任何一步出错都以非零退出。"""
    python = sys.executable
    workdir = str(paths.PACKAGE_ROOT)
    limit = f"-ExecutionTimeLimit (New-TimeSpan -Hours {task['limit_hours']})"
    if task.get("hourly"):
        triggers = ", ".join(f"(New-ScheduledTaskTrigger -Daily -At '{h:02d}:{WATCHDOG_MINUTE:02d}')"
                            for h in range(WATCHDOG_TRIGGER_COUNT))
        trigger = f"$t = @({triggers});"
    else:
        trigger = f"$t = New-ScheduledTaskTrigger -Daily -At '{task['time']}';"
    return (
        "$ErrorActionPreference = 'Stop'; "
        f"{trigger} "
        f"$a = New-ScheduledTaskAction -Execute '{python}' -Argument '-m bidwatch {task['args']}' "
        f"-WorkingDirectory '{workdir}'; "
        f"$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun "
        f"-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries {limit}; "
        f"Register-ScheduledTask -TaskName '{task['name']}' -Action $a -Trigger $t -Settings $s -Force | Out-Null"
    )


def _ps(cmd: str) -> subprocess.CompletedProcess:
    """执行一条 PowerShell。errors='replace' 必须带:解码失败会让 stdout/stderr 变成 None,丢掉错误信息。"""
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_PREFIX + cmd],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)


def _err(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    first = " ".join(text.split())[:240]
    return f"{first}(退出码 {proc.returncode})" if first else f"退出码 {proc.returncode}"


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
            print(f"[{'OK' if ok else 'FAIL'}] {t['name']}" + ("" if ok else f": {_err(proc)}"))
            if not ok:
                return 2
    if dry_run:
        print("以上为将执行的注册命令;真实注册: python -m bidwatch install-tasks --apply")
        return 0
    # 配置改了巡检时刻后,旧时刻的巡检任务会残留(名字含旧时刻):清理不在当前定义里的巡检任务
    keep = "','".join(t["name"] for t in tasks if t.get("kind") == "round")
    _ps(f"Get-ScheduledTask -TaskName '{TASK_PREFIX}-round-*' -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.TaskName -match '{_ROUND_NAME_RE.pattern}' -and @('{keep}') -notcontains $_.TaskName }} "
        f"| Unregister-ScheduledTask -Confirm:$false")
    print(f"{len(tasks)} 个计划任务已注册/更新(StartWhenAvailable 错过补跑已启用;巡检时刻取自 config.schedule.runs)")
    _ps(f"Start-ScheduledTask -TaskName '{TASK_PREFIX}-watchdog'")   # 立刻跑一次,写下心跳
    ok, results = verify_tasks()
    for passed, message in results:
        print(f"  [{'PASS' if passed else 'FAIL'}] {message}")
    return 0 if ok else 2


def set_tasks_enabled(enabled: bool) -> tuple[bool, list[tuple[bool, str]]]:
    """启用(bw start)或禁用(bw stop)全部计划任务。

    禁用后不再自动巡检,看门狗也一起停——这是有意停机,与「任务失效」不同;
    之后的 doctor 会把禁用状态报成 FAIL,提醒监控当前是停着的。
    """
    verb = "Enable" if enabled else "Disable"
    proc = _ps(f"Get-ScheduledTask -TaskName '{TASK_PREFIX}-*' -ErrorAction Stop | {verb}-ScheduledTask | Out-Null")
    if proc.returncode != 0:
        return False, [(False, f"{verb}-ScheduledTask 失败: {_err(proc)}")]
    _, results = verify_tasks()
    if enabled:
        return all(passed for passed, _ in results), results
    # 停止成功的标志恰好相反:三个任务都处于禁用状态
    return all("「Disabled」" in message for _, message in results), results


def remove_tasks() -> int:
    names = [t["name"] for t in task_definitions()]
    proc = _ps(f"Get-ScheduledTask -TaskName '{TASK_PREFIX}-*' -ErrorAction SilentlyContinue "
               f"| Unregister-ScheduledTask -Confirm:$false")
    print(("[OK] " if proc.returncode == 0 else "[SKIP/FAIL] ") + f"移除 {TASK_PREFIX}-* 任务({', '.join(names)})")
    return 0


def _boundary_variants(hm: str) -> set[str]:
    """触发时刻在任务定义里可能以本地时间或 UTC 出现,两种写法都接受。"""
    from datetime import datetime, timezone
    local = datetime.strptime(hm, "%H:%M")
    variants = {f"T{hm}"}
    try:
        tz = datetime.now().astimezone().tzinfo
        variants.add("T" + local.replace(tzinfo=tz).astimezone(timezone.utc).strftime("%H:%M"))
    except Exception:
        pass
    return variants


def verify_tasks() -> tuple[bool, list[tuple[bool, str]]]:
    """doctor 用(RR-04)。返回 (总体是否通过, [(该项是否通过, 说明), …]):任务存在、动作参数一致、
    巡检任务触发时刻与配置一致、看门狗确有 24 个每小时触发器、电池策略正确、每个任务都有下一次运行时间。"""
    ok = True
    results: list[tuple[bool, str]] = []
    for t in task_definitions():
        ps = (
            "$t = Get-ScheduledTask -TaskName '" + t["name"] + "' -ErrorAction SilentlyContinue; "
            "if ($t) { $i = $t | Get-ScheduledTaskInfo; "
            "Write-Output ('ARGS=' + $t.Actions[0].Arguments); "
            "Write-Output ('BOUNDARY=' + $t.Triggers[0].StartBoundary); "
            "Write-Output ('TRIGGERS=' + @($t.Triggers).Count); "
            "if ($i.NextRunTime) { Write-Output ('NEXT=' + $i.NextRunTime.ToString('s')) } else { Write-Output 'NEXT=' }; "
            "Write-Output ('BATTERY=' + $t.Settings.DisallowStartIfOnBatteries); "
            "Write-Output ('STATE=' + [string]$t.State) } "
            "else { Write-Output 'MISSING' }"
        )
        proc = _ps(ps)
        fields = dict(line.split("=", 1) for line in (proc.stdout or "").splitlines() if "=" in line)

        def fail(message: str) -> tuple[bool, str]:
            nonlocal ok
            ok = False
            return (False, message)

        if "ARGS" not in fields:
            results.append(fail(f"{t['name']}: 未注册"))
        elif t["args"] not in fields.get("ARGS", ""):
            results.append(fail(f"{t['name']}: 已注册,但动作参数不一致(install-tasks --apply 可更新)"))
        elif t.get("kind") == "round" and not any(v in fields.get("BOUNDARY", "")
                                                   for v in _boundary_variants(t["time"])):
            results.append(fail(f"{t['name']}: 触发时刻与配置不一致(任务 {fields.get('BOUNDARY')},"
                                f"配置 {t['time']};install-tasks --apply 可更新)"))
        elif t.get("kind") == "watchdog" and fields.get("TRIGGERS") != str(WATCHDOG_TRIGGER_COUNT):
            results.append(fail(f"{t['name']}: 已注册,但只有 {fields.get('TRIGGERS') or '0'} 个触发器"
                                f"(应为 {WATCHDOG_TRIGGER_COUNT} 个每小时触发器;install-tasks --apply 可修正)"))
        elif fields.get("STATE") not in ("Ready", "Running"):
            results.append(fail(f"{t['name']}: 任务当前是「{fields.get('STATE') or '未知'}」状态,"
                                "不会自动运行(被禁用时用 bw start 重新启用)"))
        elif fields.get("BATTERY") == "True":
            results.append(fail(f"{t['name']}: 电池供电时不允许启动(到点会静默跳过;install-tasks --apply 可修正)"))
        elif not fields.get("NEXT"):
            results.append(fail(f"{t['name']}: 已注册,但没有下一次运行时间(install-tasks --apply 可修正)"))
        else:
            when = (f"触发 {t['time']}" if t.get("kind") == "round"
                    else f"每小时第 {WATCHDOG_MINUTE} 分({WATCHDOG_TRIGGER_COUNT} 个每日触发器)")
            results.append((True, f"{t['name']}: 已注册,{when},"
                                  f"下次 {fields['NEXT'][5:16].replace('T', ' ')}"))
    return ok, results
