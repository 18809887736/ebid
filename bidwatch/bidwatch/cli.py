"""CLI 壳(设计稿 §11 命令表)。P0 实现 run/watchdog/doctor;其余子命令为分期占位,调用即提示并退出码 2。"""

from __future__ import annotations

import argparse
import sys

from . import __version__, exitcodes, paths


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
    p_auth.add_argument("--code-file", default=None,
                        help="从文件读取账号与授权码(不经终端输入;一行账号、一行授权码,读取成功后删除该文件)")

    p_slot = sub.add_parser("run-scheduled", help="按 config.schedule.runs 补跑当日漏掉的槽位(任务计划入口)")

    p_it = sub.add_parser("install-tasks", help="注册/更新 3 个计划任务(RR-04;默认 dry-run)")
    p_it.add_argument("--apply", action="store_true", help="真实注册(上线日执行,设计稿 §14)")
    p_it.add_argument("--remove", action="store_true", help="移除已注册任务")

    p_mg = sub.add_parser("migrate", help="导入 v2.1/v1 旧数据(Q-10;首封邮件发出前由用户过目)")
    p_mg.add_argument("--legacy-db", default=str(paths.PACKAGE_ROOT.parent / "legacy" / "ebid-monitor" / "data" / "ebid.db"))
    p_mg.add_argument("--v1-seen", default=str(paths.PACKAGE_ROOT.parent / "legacy" / "old" / "data" / "seen.json"))
    p_mg.add_argument("--dry-run", action="store_true")

    p_h = sub.add_parser("history", help="只读检索历史公告/导出 CSV(OPS-11)")
    p_h.add_argument("--kw", default="")
    p_h.add_argument("--site", default="")
    p_h.add_argument("--status", default="", choices=["", "pending", "notified", "baselined", "gray"])
    p_h.add_argument("--days", type=int, default=None)
    p_h.add_argument("--limit", type=int, default=50)
    p_h.add_argument("--export", default=None, help="导出 CSV 路径")

    p_v = sub.add_parser("vocab", help="词库预演:对最近扫描到的全部公告标题(含未命中)试一遍词库(OPS-11/Q-11)")
    p_v.add_argument("--days", type=int, default=7)
    p_v.add_argument("--include", default=None, help="临时核心词,逗号分隔(不传则用 config 里的)")
    p_v.add_argument("--batch", dest="batch", default=None, help="临时批次穿透词,逗号分隔")
    p_v.add_argument("--exclude", default=None, help="临时排除词,逗号分隔")
    p_v.add_argument("--show", type=int, default=30, help="每类最多列出多少条")

    sub.add_parser("status", help="运行状态一览:最近几轮、各站、待发、看门狗、计划任务(OPS-03)")
    p_setup = sub.add_parser("setup", help="上线引导(OPS-10):自检 → 凭据与真实测试邮件 → 验证轮,三步都过才算可以开启通知")
    p_setup.add_argument("--no-mail", action="store_true",
                        help="演练模式:第 2 步只检查凭据是否已存,不真实发信")
    for _name, _help in (("start", "启用计划任务,恢复自动巡检(OPS-01)"),
                         ("stop", "禁用全部计划任务:有意停机,巡检与看门狗都停(OPS-01)"),
                         ("restart", "禁用后再启用计划任务(OPS-01)")):
        sub.add_parser(_name, help=_help)
    p_log = sub.add_parser("log", help="看最近的运行日志(默认 40 行)")
    p_log.add_argument("--lines", type=int, default=40)
    p_st = sub.add_parser("selftest", help="标定回归(SITE-G5;夹具默认,--live 真站)")
    p_st.add_argument("--site", required=True)
    p_st.add_argument("--live", action="store_true")
    p_slot.add_argument("--slot", help="槽位标识;与 config.yaml 的 runs 顺序对应")

    args = parser.parse_args(argv)

    if args.cmd == "run":
        from .engine import run_round
        return run_round(trigger="scheduled" if args.slot else "manual", slot=args.slot,
                         site=args.site, kw=args.kw, from_date=args.from_date)

    if args.cmd == "run-scheduled":
        # FR-02:遍历 config.schedule.runs,当日已过触发时刻且未完成的槽位依次补跑
        from datetime import datetime

        from .config import load_config
        from .engine import run_round
        from .logsetup import setup_logging
        from .schedule import slot_names
        from .storage import db, repo
        log = setup_logging()
        config = load_config(paths.CONFIG_PATH)
        names = slot_names(config.schedule_runs)   # 与计划任务参数同一套槽位名
        now = datetime.now()
        code = exitcodes.OK
        conn = db.connect(paths.DB_PATH)
        db.init_schema(conn)
        for i, hm in enumerate(config.schedule_runs):
            h, m = map(int, hm.split(":"))
            slot_at = now.replace(hour=h, minute=m, second=0, microsecond=0)
            slot = names[i]
            if slot_at > now:
                log.info("槽位 %s(%s) 未到触发时刻,跳过", hm, slot)
                continue
            if repo.slot_done(conn, now.strftime("%Y-%m-%d"), slot):
                log.info("槽位 %s(%s) 当日已完成", hm, slot)
                continue
            conn.close()
            code = exitcodes.worst(code, run_round(trigger="scheduled", slot=slot))
            conn = db.connect(paths.DB_PATH)
        conn.close()
        return code

    if args.cmd == "watchdog":
        from .watchdog import run_watchdog
        return run_watchdog()

    if args.cmd == "doctor":
        from .doctor import run_doctor
        return run_doctor(ego_smoke=args.ego_smoke)

    if args.cmd == "install-tasks":
        from .schedule import install_tasks, remove_tasks
        if args.remove:
            return remove_tasks()
        return install_tasks(dry_run=not args.apply)

    if args.cmd == "migrate":
        from pathlib import Path as _P

        from .logsetup import setup_logging
        from .storage import db, migrate
        setup_logging()
        conn = db.connect(paths.DB_PATH)
        db.init_schema(conn)
        print(f"迁移 v2.1 待发(源: {args.legacy_db})" + ("[dry-run]" if args.dry_run else ""))
        s1 = migrate.migrate_legacy_db(_P(args.legacy_db), conn, dry_run=args.dry_run)
        print(f"  → 待发导入 {s1['pending']} 条(跳过已通知 {s1['skipped_notified']}、重复 {s1['skipped_dup']})")
        print(f"迁移 v1 已见清单(源: {args.v1_seen})" + ("[dry-run]" if args.dry_run else ""))
        s2 = migrate.migrate_v1_seen(_P(args.v1_seen), conn, dry_run=args.dry_run)
        print(f"  → 已通知导入 {s2['notified']} 条(跳过重复 {s2['skipped_dup']})")
        if not args.dry_run:
            print("完成。Q-10:首封邮件发出前请先 history --status pending 过目。")
        conn.close()
        return exitcodes.OK

    if args.cmd == "history":
        from .history import DatabaseMissing, export_csv, print_history, query_notices
        try:
            rows = query_notices(kw=args.kw, site=args.site, status=args.status,
                                 days=args.days, limit=args.limit)
        except DatabaseMissing as e:
            print(e)
            return exitcodes.ALERT
        print_history(rows)
        if args.export:
            out = export_csv(rows, args.export)
            print(f"已导出: {out}")
        return exitcodes.OK

    if args.cmd == "vocab":
        from .history import preview_vocab

        def split(value):
            return [w.strip() for w in value.split(",") if w.strip()] if value else None
        return preview_vocab(days=args.days, include=split(args.include), batch_penetrate=split(args.batch),
                           exclude=split(args.exclude), show=args.show)

    if args.cmd in ("start", "stop", "restart"):
        from .schedule import set_tasks_enabled
        if args.cmd == "restart":
            set_tasks_enabled(False)
        ok, results = set_tasks_enabled(args.cmd != "stop")
        for passed, message in results:
            print(f"  [{'PASS' if passed else 'FAIL'}] {message}")
        if args.cmd == "stop":
            print("监控已停止:计划任务全部禁用,不会再自动巡检(bw start 恢复)" if ok
                  else "停止未完成,请看上面各项")
        else:
            print("监控已恢复:计划任务已启用" if ok else "恢复未完成,请看上面各项")
        return exitcodes.OK if ok else exitcodes.ALERT

    if args.cmd == "setup":
        return _setup(send_mail=not args.no_mail)

    if args.cmd == "log":
        return _print_log(args.lines)

    if args.cmd == "status":
        from .status import print_status
        return print_status()

    if args.cmd == "selftest":
        from .selftest import run_selftest
        return run_selftest(args.site, live=args.live)

    if args.cmd == "mail-test":
        return _mail_test()

    if args.cmd == "auth":
        return _auth(getattr(args, "auth_cmd", "status"), getattr(args, "channel", None),
                     getattr(args, "code_file", None))

    print(f"「{args.cmd}」尚未实现——分期见 docs/design/架构设计.md §17。")
    return exitcodes.ALERT


def _setup(send_mail: bool = True) -> int:
    """上线引导(OPS-10,设计稿 §14):第 1 步自检,第 2 步凭据加一封真实测试邮件,第 3 步跑一轮验证。
    三步都通过,才建议把 notify.enabled 打开并注册计划任务;任何一步失败都会停下并说明下一步怎么做。"""
    from .doctor import collect_checks
    from .engine import run_round
    from .logsetup import setup_logging

    setup_logging()
    print("bidwatch 上线引导:三步都通过才算可以开启通知。\n")
    print("第 1 步 / 3:自检")
    checks = collect_checks()
    hard = [(s, name, detail) for s, name, detail in checks
            if s == "FAIL" and name not in ("看门狗心跳",)]      # 看门狗要等计划任务注册后才有心跳
    soft = [(s, name, detail) for s, name, detail in checks if s != "PASS" and (s, name, detail) not in hard]
    for s, name, detail in hard:
        print(f"  [FAIL] {name}: {detail}")
    for s, name, detail in soft:
        later = "。注册计划任务后复查" if name in ("看门狗心跳", "任务计划") else ""
        print(f"  [{s}] {name}: {detail}{later}")
    if hard:
        print("\n第 1 步未通过:先按上面的 FAIL 项修好,再重新运行 bw setup。")
        return exitcodes.ALERT
    print("  第 1 步通过。\n")

    print("第 2 步 / 3:邮件通道(凭据 + 一封真实测试邮件)")
    mail_rc = _mail_test() if send_mail else _credentials_present()
    if mail_rc != exitcodes.OK:
        print("\n第 2 步未通过:没有可用的邮件通道,或测试邮件没有发出。")
        print("  配置凭据:bw auth set smtp_primary --code-file <文件>(文件里一行账号、一行授权码)")
        print("  然后重新运行 bw setup。")
        return mail_rc
    if send_mail:
        print("  第 2 步通过:请确认测试邮件已经进了收件箱。\n")
    else:
        print("  第 2 步通过(演练模式,没有发信)。\n")

    print("第 3 步 / 3:验证轮(按当前配置采集;notify.enabled 为 false 时只记录不发信)")
    round_rc = run_round(trigger="manual")
    if round_rc not in (exitcodes.OK,):
        print(f"\n第 3 步未通过:验证轮退出码 {round_rc}(2 站点告警或配置错误,3 邮件失败,4 等锁顺延)。")
        print("  用 bw status 与 bw log 看是哪一站、什么原因。")
        return round_rc
    print("  第 3 步通过。\n")
    print("三步全部通过。接下来:")
    print("  1. 新接入的站点先保持 gray: true 观察至少 3 天(用 bw history --status gray 看命中)。")
    print("  2. 确认无误后,把 config.yaml 里 notify.enabled 设为 true。")
    print("  3. 运行 bw install-tasks --apply 注册计划任务,再用 bw doctor 复查。")
    return exitcodes.OK


def _credentials_present() -> int:
    """演练模式的第 2 步:只看凭据是否已存,不发信。"""
    from . import secrets
    from .config import load_config

    try:
        config = load_config(paths.CONFIG_PATH)
    except Exception as e:
        print(f"  [FAIL] 配置读取失败: {e}")
        return exitcodes.ALERT
    ok = False
    for name in ("smtp_primary", "smtp_secondary"):
        if getattr(config, name, None) is None:
            continue
        present = secrets.load_password(name) is not None
        print(f"  [{'PASS' if present else 'FAIL'}] {name}: {'凭据已存' if present else '凭据未配置'}")
        ok = ok or present
    return exitcodes.OK if ok else exitcodes.ALERT


def _print_log(lines: int) -> int:
    """打印运行日志末尾若干行(FR-38):日志自动滚动,这里只读当前文件。"""
    from . import paths

    path = paths.LOG_DIR / "bidwatch.log"
    if not path.exists():
        print(f"还没有日志文件: {path}")
        return exitcodes.OK
    with open(path, encoding="utf-8", errors="replace") as f:
        tail = f.readlines()[-max(1, min(lines, 500)):]
    print("".join(tail), end="")
    return exitcodes.OK


def _mail_test() -> int:
    """D-20 上线门槛:两个渠道各发一封真实测试邮件。"""
    import getpass

    from . import paths
    from .config import load_config, ConfigError
    from .logsetup import setup_logging
    from .notify.mailer import Mailer, smtp_send, sender_name_of
    from . import secrets

    log = setup_logging()
    try:
        config = load_config(paths.CONFIG_PATH)
    except ConfigError as e:
        print(f"[配置错误] {e}")
        return exitcodes.ALERT
    sender_name = sender_name_of(config)
    results = {}
    for name in ("smtp_primary", "smtp_secondary"):
        cfg = getattr(config, name)
        if cfg is None:
            continue   # config 未配置的渠道不参与判定(D-22:单通道 QQ)
        creds = secrets.load_password(name)
        if creds is None:
            print(f"[SKIP] {name}: 凭据未配置(auth set {name})")
            results[name] = False
            continue
        user, password = creds
        receiver = cfg.receiver or user
        ok = smtp_send(cfg, password, receiver, "bidwatch 测试邮件",
                       "<p>bidwatch 真实测试邮件(D-20 上线门槛)。</p>", "bidwatch 真实测试邮件。",
                       sender_name=sender_name)
        results[name] = ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name} -> {receiver}(发件人显示名「{sender_name}」)")
    if not results:
        print("config.yaml 的 notify 段未配置任何 SMTP 通道。")
        return exitcodes.ALERT
    if not any(results.values()):
        print("没有任何渠道发送成功——不能上线(RR-05/D-20)。")
        return exitcodes.ALERT
    ok_all = all(results.values())
    print("结论:", "已配置渠道全部送达,可进入上线流程" if ok_all else "仅部分渠道送达,先修失败通道")
    return exitcodes.OK if ok_all else exitcodes.ALERT


def _mask_addr(addr: str) -> str:
    at = addr.find("@")
    return (addr[:2] + "***" + addr[at:]) if at > 2 else "***"


def _parse_code_file(path_str: str) -> tuple[str | None, str]:
    """文件通道的解析:账号=含 @ 的那一行;授权码=其余最后一个非空行(允许「授权码: xxx」这类前缀)。"""
    from pathlib import Path
    p = Path(path_str)
    if not p.exists():
        raise ValueError(f"文件不存在: {p}")
    user, code = None, ""
    for ln in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        value = ln.strip()
        for sep in (":", "：", "="):
            if sep in value and len(value.split(sep, 1)[1].strip()) >= 8:
                value = value.split(sep, 1)[1].strip()
        value = value.strip().strip('"').strip("'")
        if "@" in value and " " not in value:
            user = value
        elif value:
            code = value
    return user, code


def _store_credential(channel: str, user: str, password: str) -> int:
    """写入 DPAPI 凭据库并回读校验;输出里不出现授权码本身。"""
    from . import paths, secrets
    secrets.store_password(channel, user, password)
    store_path = paths.RUNTIME_DIR / "secrets.json"
    if not store_path.exists():
        print(f"[FAIL] 写入后文件仍不存在: {store_path}(请把本行与上面的报错发给我)")
        return exitcodes.ALERT
    check = secrets.load_password(channel)
    if not check or check[1] != password:
        print("[FAIL] 写入后回读校验不一致,请重试")
        return exitcodes.ALERT
    print(f"[OK] {channel} 凭据已写入并回读校验通过: {store_path}"
          f"(账号 {_mask_addr(user)},授权码 {len(password)} 位)")
    return exitcodes.OK


def _auth(cmd: str, channel: str | None, code_file: str | None = None) -> int:
    """auth set <channel> [--code-file 文件]:写入 DPAPI 凭据库;auth status:查看配置状态。

    文件通道不经终端输入——隐藏式密码输入在部分终端里读不到内容,是此前两次写入失败的可能原因。
    """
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
            if cfg is None:
                continue   # 未配置的渠道不显示(D-22:单通道 QQ)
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
        # 发件账号默认顺序:config 的 sender → receiver → 收件人(agently);单用户自发自收场景下三者相同
        default_user = ((cfg.sender if cfg else "") or (cfg.receiver if cfg else "")
                        or ((config.raw.get("notify") or {}).get("agently_receiver") or ""))
        if code_file:
            try:
                file_user, password = _parse_code_file(code_file)
            except ValueError as e:
                print(f"[FAIL] {e}")
                return exitcodes.ALERT
            user = file_user or default_user
        else:
            import getpass
            user = default_user or input("发件账号(sender): ").strip()
            password = getpass.getpass("SMTP 授权码/密码: ")
        if not password:
            print("授权码为空,取消")
            return exitcodes.ALERT
        if len(password) < 8 or any(ch.isspace() for ch in password):
            print(f"[FAIL] 授权码格式不像授权码(读到 {len(password)} 位或含空格),未写入")
            return exitcodes.ALERT
        if not user or "@" not in user:
            print("[FAIL] 发件账号缺失或不像邮箱地址,未写入")
            return exitcodes.ALERT
        rc = _store_credential(channel, user, password)
        if rc == exitcodes.OK and code_file:
            from pathlib import Path as _P
            _P(code_file).unlink(missing_ok=True)   # 明文授权码文件用完即删
            print(f"已删除明文文件: {code_file}")
        return rc

    print(f"未知 auth 子命令: {cmd}")
    return exitcodes.ALERT


if __name__ == "__main__":
    sys.exit(main())
