"""ego 节点(A6,设计稿 §4.1)。

复用实测通道:`ego-browser nodejs -e "await import('<ego_bridge.mjs>')"`(host_cdt_rpa.ps1:7 同法),
结果走 stdout NDJSON。超时杀进程(FR-14)。CDP 路线未验证,不采用。

参数传递(2026-12-11 实测修正):ego 的脚本环境在浏览器进程存活期间不反映后续调用传入的环境变量
(第二次调用拿到的仍是第一次那一组——门户站因此曾每轮只查到第一个关键词)。所以参数不走 env,
而是写进每次执行的代码串,经全局 __BW 交给桥脚本。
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


def build_code(task: str, keywords: list[str], pages: int = 1, cdp_url: str = "",
               extra: dict | None = None) -> str:
    """生成交给 ego 执行的代码串:参数经全局 __BW 传入(见模块说明),随后导入桥脚本。"""
    cfg = json.dumps({"task": str(task), "keywords": [str(k) for k in keywords],
                      "pages": int(pages), "cdp": cdp_url, **(extra or {})}, ensure_ascii=False)
    return f"globalThis.__BW = {cfg}; await import('{_BRIDGE.as_uri()}')"


def run_task(task: str, keywords: list[str], *, exe: str = "ego-browser",
             timeout_s: int = 240, pages: int = 1, cdp_url: str = "",
             extra: dict | None = None) -> EgoResult:
    """执行一次桥任务;任何异常/超时都归为 ok=False(站点告警,不降级——防静默漏公告)。"""
    cmd = [exe, "nodejs", "-e", build_code(task, keywords, pages, cdp_url, extra)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s)
    except subprocess.TimeoutExpired:
        log.warning("ego 桥超时(>%ss),任务=%s", timeout_s, task)
        return EgoResult(rows=[], ok=False, error=f"超时(>{timeout_s}s)")
    except FileNotFoundError:
        log.error("ego-browser 命令不可用(P-12:检查 PATH 与 active_version_dir 链接)")
        return EgoResult(rows=[], ok=False, error="ego-browser 不可用")
    except OSError as e:
        # 其余启动失败(无执行权限、不是可执行文件等)同样归为失败,不把异常抛给整轮
        log.error("ego 桥启动失败: %s(任务=%s)", e, task)
        return EgoResult(rows=[], ok=False, error=f"启动失败: {e}")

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
            row = dict(msg.get("row") or {})
            row["_page"] = msg.get("page", 1)   # 页号与关键词随行携带(适配器按页做增量停止)
            row["_kw"] = msg.get("kw")
            rows.append(row)
        elif msg.get("type") == "done":
            done_ok = bool(msg.get("ok"))
            done_err = msg.get("error") or None
    if proc.returncode != 0 and not rows:
        return EgoResult(rows=[], ok=False, error=done_err or f"退出码 {proc.returncode}")
    if not done_ok:
        # 中途失败时可能已经有部分行:仍按失败处理,否则只查到前几个关键词的那一轮会被当成完整成功
        return EgoResult(rows=rows, ok=False, error=done_err or "桥未报告完成")
    return EgoResult(rows=rows, ok=True, error=None)
