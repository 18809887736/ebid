"""ego 节点(A6,设计稿 §4.1)。

复用实测通道:`ego-browser nodejs -e "await import('<ego_bridge.mjs>')"`(host_cdt_rpa.ps1:7 同法),
桥脚本参数走环境变量,结果走 stdout NDJSON。超时杀进程(FR-14)。CDP 路线未验证,不采用。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("bidwatch.nodes.ego")

_BRIDGE = Path(__file__).with_name("ego_bridge.mjs")


@dataclass
class EgoResult:
    rows: list[dict]
    ok: bool
    error: str | None = None


def run_task(task: str, keywords: list[str], *, exe: str = "ego-browser",
             timeout_s: int = 240, pages: int = 1, cdp_url: str = "") -> EgoResult:
    """执行一次桥任务;任何异常/超时都归为 ok=False(站点告警,不降级——防静默漏公告)。"""
    env = os.environ.copy()
    env.update({
        "BW_TASK": task,
        "BW_KEYWORDS": "|".join(keywords),
        "BW_PAGES": str(pages),
        "BW_CDP": cdp_url,
    })
    cmd = [exe, "nodejs", "-e", f"await import('{_BRIDGE.as_uri()}')"]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s)
    except subprocess.TimeoutExpired:
        log.warning("ego 桥超时(>%ss),任务=%s", timeout_s, task)
        return EgoResult(rows=[], ok=False, error=f"超时(>{timeout_s}s)")
    except FileNotFoundError:
        log.error("ego-browser 命令不可用(P-12:检查 PATH 与 active_version_dir 链接)")
        return EgoResult(rows=[], ok=False, error="ego-browser 不可用")

    rows: list[dict] = []
    done_ok, done_err = False, None
    # ego 的 nodejs 环境把 console.log 重定向到自身日志流:NDJSON 在 stdout/stderr 都可能出现
    lines = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue  # 非协议行忽略(带 [ego-bridge] 前缀的日志不会以 { 开头)
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "row":
            rows.append(msg.get("row") or {})
        elif msg.get("type") == "done":
            done_ok = bool(msg.get("ok"))
            done_err = msg.get("error") or None
    if proc.returncode != 0 and not rows:
        return EgoResult(rows=[], ok=False, error=done_err or f"退出码 {proc.returncode}")
    if not done_ok and not rows:
        return EgoResult(rows=[], ok=False, error=done_err or "桥未报告完成")
    return EgoResult(rows=rows, ok=True, error=done_err)
