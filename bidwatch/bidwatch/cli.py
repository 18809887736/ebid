"""CLI 壳(设计稿 §11 命令表)。P0 实现 run/watchdog/doctor;其余子命令为分期占位,调用即提示并退出码 2。"""

from __future__ import annotations

import argparse
import sys

from . import __version__, exitcodes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bidwatch", description="电力 AVC/AGC 招标公告监控")
    parser.add_argument("--version", action="version", version=f"bidwatch {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="执行一轮巡检(定时/手动同路径)")
    p_run.add_argument("--slot", choices=None, help="定时槽位名(如 morning/afternoon);不带则为手动轮")
    p_run.add_argument("--site", help="手动轮:只跑单站(FR-07)")
    p_run.add_argument("--kw", nargs="*", help="手动轮:临时关键词(FR-07)")
    p_run.add_argument("--from", dest="from_date", help="手动轮:指定时间窗口起点 YYYY-MM-DD(FR-07)")

    sub.add_parser("watchdog", help="看门狗一轮(RR-01)")
    p_doc = sub.add_parser("doctor", help="自检(OPS-05)")
    p_doc.add_argument("--ego-smoke", action="store_true", help="真开 ego-browser 冒烟(P3)")

    p_slot = sub.add_parser("run-scheduled", help="按 config.schedule.runs 自动判断应跑槽位(任务计划入口)")
    p_slot.add_argument("--slot", help="槽位标识;与 config.yaml 的 runs 顺序对应")

    for name, help_text in [
        ("install-tasks", "注册/更新 3 个计划任务(RR-04,P3)"),
        ("mail-test", "双通道各发一封真实测试邮件(P2)"),
        ("history", "只读检索历史公告/导出 CSV(OPS-11,P3)"),
        ("vocab", "词库对最近公告预演匹配(OPS-11,P3)"),
        ("migrate", "导入 v2.1/v1 旧数据(Q-10,P3)"),
        ("auth", "凭据写入 Windows 凭据管理器(P2)"),
        ("selftest", "标定回归(SITE-G5,P4)"),
    ]:
        sub.add_parser(name, help=help_text)

    args = parser.parse_args(argv)

    if args.cmd == "run":
        from .engine import run_round
        return run_round(trigger="scheduled" if args.slot else "manual", slot=args.slot,
                         site=args.site, kw=args.kw, from_date=args.from_date)

    if args.cmd == "run-scheduled":
        # P0 简化:直接等价于 run --slot;P3 结合 config.schedule.runs 判断漏跑补跑。
        from .engine import run_round
        return run_round(trigger="scheduled", slot=args.slot)

    if args.cmd == "watchdog":
        from .watchdog import run_watchdog
        return run_watchdog()

    if args.cmd == "doctor":
        from .doctor import run_doctor
        return run_doctor(ego_smoke=args.ego_smoke)

    print(f"「{args.cmd}」尚未实现——分期见 docs/design/架构设计.md §17。")
    return exitcodes.ALERT


if __name__ == "__main__":
    sys.exit(main())
