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

    sub.add_parser("mail-test", help="双通道各发一封真实测试邮件(D-20 门槛)")

    p_auth = sub.add_parser("auth", help="凭据管理(DPAPI)")
    p_auth.add_argument("auth_cmd", nargs="?", default="status", choices=["set", "status"])
    p_auth.add_argument("channel", nargs="?", default=None)

    p_slot = sub.add_parser("run-scheduled", help="按 config.schedule.runs 自动判断应跑槽位(任务计划入口)")
    p_slot.add_argument("--slot", help="槽位标识;与 config.yaml 的 runs 顺序对应")

    for name, help_text in [
        ("install-tasks", "注册/更新 3 个计划任务(RR-04,P3)"),
        ("history", "只读检索历史公告/导出 CSV(OPS-11,P3)"),
        ("vocab", "词库对最近公告预演匹配(OPS-11,P3)"),
        ("migrate", "导入 v2.1/v1 旧数据(Q-10,P3)"),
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

    if args.cmd == "mail-test":
        return _mail_test()

    if args.cmd == "auth":
        return _auth(getattr(args, "auth_cmd", "status"), getattr(args, "channel", None))

    print(f"「{args.cmd}」尚未实现——分期见 docs/design/架构设计.md §17。")
    return exitcodes.ALERT


def _mail_test() -> int:
    """D-20 上线门槛:两个渠道各发一封真实测试邮件。"""
    import getpass

    from . import paths
    from .config import load_config, ConfigError
    from .logsetup import setup_logging
    from .notify.mailer import Mailer, smtp_send
    from . import secrets

    log = setup_logging()
    try:
        config = load_config(paths.CONFIG_PATH)
    except ConfigError as e:
        print(f"[配置错误] {e}")
        return exitcodes.ALERT
    results = {}
    for name in ("smtp_primary", "smtp_secondary"):
        cfg = getattr(config, name)
        if cfg is None:
            print(f"[SKIP] {name}: 配置缺失")
            results[name] = False
            continue
        creds = secrets.load_password(name)
        if creds is None:
            print(f"[SKIP] {name}: 凭据未配置(auth set {name})")
            results[name] = False
            continue
        user, password = creds
        receiver = cfg.receiver or user
        ok = smtp_send(cfg, password, receiver, "bidwatch 测试邮件",
                       "<p>bidwatch 真实测试邮件(D-20 上线门槛)。</p>", "bidwatch 真实测试邮件。")
        results[name] = ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name} -> {receiver}")
    if not any(results.values()):
        print("没有任何渠道发送成功——不能上线(RR-05/D-20)。")
        return exitcodes.ALERT
    ok_all = all(results.values())
    print("结论:", "双通道均送达,可进入上线流程" if ok_all else "仅部分渠道送达,先修失败通道")
    return exitcodes.OK if ok_all else exitcodes.ALERT


def _auth(cmd: str, channel: str | None) -> int:
    """auth set <channel>:写入 DPAPI 凭据库;auth status:查看配置状态。"""
    import getpass

    from . import paths, secrets
    from .config import load_config, ConfigError

    if cmd == "status":
        try:
            config = load_config(paths.CONFIG_PATH)
        except ConfigError as e:
            print(f"[配置错误] {e}")
            return exitcodes.ALERT
        for name in ("smtp_primary", "smtp_secondary"):
            cfg = getattr(config, name)
            creds = secrets.load_password(name)
            state = "凭据已存" if creds else "凭据未配置"
            print(f"{name}: {'配置在' if cfg else '配置缺失'} | {state}"
                  + (f" (user={creds[0]})" if creds else ""))
        return exitcodes.OK

    if cmd == "set":
        if channel not in ("smtp_primary", "smtp_secondary"):
            print("用法: python -m bidwatch auth set smtp_primary|smtp_secondary")
            return exitcodes.ALERT
        try:
            config = load_config(paths.CONFIG_PATH)
        except ConfigError as e:
            print(f"[配置错误] {e}")
            return exitcodes.ALERT
        cfg = getattr(config, channel)
        user = (cfg.sender if cfg else "") or input("发件账号(sender): ").strip()
        password = getpass.getpass("SMTP 授权码/密码: ")
        if not password:
            print("密码为空,取消")
            return exitcodes.ALERT
        secrets.store_password(channel, user, password)
        print(f"{channel} 凭据已写入 DPAPI 库(runtime/secrets.json,gitignored)")
        return exitcodes.OK

    print(f"未知 auth 子命令: {cmd}")
    return exitcodes.ALERT


if __name__ == "__main__":
    sys.exit(main())
