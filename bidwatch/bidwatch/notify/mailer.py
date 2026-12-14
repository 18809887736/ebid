"""SMTP 发送(FR-30/36)与送达台账编排(DATA-24,范本 BidMonitor storage.py:265-282)。

语义:逐渠道只发「该渠道尚未成功送达」的公告;全渠道都成功才标 notified(FR-29);
单渠道成功留台账,重发只补缺口(FR-31)。smtp_send 可注入以便测试。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import smtplib
import ssl
import subprocess
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .. import paths
from .. import secrets
from ..config import AppConfig, SmtpConfig
from ..storage import repo

log = logging.getLogger("bidwatch.notify.mailer")

DEFAULT_SENDER_NAME = "bidwatch 监控"


def sender_name_of(config) -> str:
    """发件人显示名:config 的 notify.sender_name,未配置时用缺省值。"""
    try:
        return str(((getattr(config, "raw", None) or {}).get("notify") or {}).get("sender_name")
                   or DEFAULT_SENDER_NAME)
    except Exception:
        return DEFAULT_SENDER_NAME


def build_message(cfg: SmtpConfig, receiver: str, subject: str,
                  html_part: str, text_part: str, sender_name: str = DEFAULT_SENDER_NAME):
    """组装邮件;发件人带显示名(非 ASCII 名按 RFC 2047 编码),便于用户按发件人建收信规则。"""
    from email.utils import formataddr
    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((sender_name, cfg.sender))
    msg["To"] = receiver
    msg.attach(MIMEText(text_part, "plain", "utf-8"))
    msg.attach(MIMEText(html_part, "html", "utf-8"))
    return msg


def smtp_send(cfg: SmtpConfig, password: str, receiver: str, subject: str,
              html_part: str, text_part: str, *, sender_name: str = DEFAULT_SENDER_NAME) -> bool:
    """真实 SMTP 发送(可注入替换;前六个位置参数是注入实现的稳定契约)。"""
    if not (cfg.host and cfg.sender and receiver and password):
        log.error("SMTP 配置不完整: host=%s sender=%s receiver=%s 有无密码=%s",
                  cfg.host, cfg.sender, receiver, bool(password))
        return False
    msg = build_message(cfg, receiver, subject, html_part, text_part, sender_name)
    try:
        if cfg.ssl:
            server = smtplib.SMTP_SSL(cfg.host, cfg.port, context=ssl.create_default_context(), timeout=30)
        else:
            server = smtplib.SMTP(cfg.host, cfg.port, timeout=30)
            server.starttls()
        try:
            server.login(cfg.sender, password)
            server.sendmail(cfg.sender, [receiver], msg.as_string())
        finally:
            server.quit()
        return True
    except Exception as e:
        log.error("SMTP 发送失败(%s): %s", cfg.provider or cfg.host, e)
        return False


def agently_send(receiver: str, subject: str, html_part: str, exe: str | None = None) -> bool:
    """过渡通道(D-20 前):agently-cli 发信(v1 实测送达的同一命令形态)。

    CLI 要求 body-file 相对路径;引擎 cwd=bidwatch 根,正文写到 runtime/mail_body.html。
    引擎自动完成两阶段确认(监控日报发给机主本人,v1 验证的设计行为;
    会话内由助手代发的场景仍遵循 agently-mail skill 的人工确认规则)。
    exe:可执行解析(config 全路径 → shutil.which);.CMD/.BAT 经 cmd /c 包装。
    返回 False 时由调用方按 FR-29/31 保留待发重试。
    """
    body_file = paths.RUNTIME_DIR / "mail_body.html"
    body_file.parent.mkdir(parents=True, exist_ok=True)
    body_file.write_text(html_part, encoding="utf-8")

    resolved = exe or shutil.which("agently-cli")
    if not resolved:
        log.error("agently-cli 不可执行(shutil.which 找不到,检查 PATH 或配置 notify.agently_exe)")
        return False
    if resolved.lower().endswith((".cmd", ".bat")):
        base = ["cmd.exe", "/c", resolved]
    else:
        base = [resolved]
    base += ["message", "+send", "--to", receiver, "--subject", subject,
             "--body-file", "runtime/mail_body.html", "--body-format", "html"]

    def _run(with_token: str | None) -> dict:
        cmd = list(base) + (["--confirmation-token", with_token] if with_token else [])
        # agently-cli 按 AGENTLY_WORKSPACE 隔离令牌存储(未设时靠 CLAUDECODE 等变量探测)——
        # 任务计划的干净环境探测不到,显式对齐 auth login 时的 claude 工作区
        env = {**os.environ, "AGENTLY_WORKSPACE": "claude"}
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=90, cwd=str(paths.PACKAGE_ROOT), env=env)
        try:
            return json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            return {}

    try:
        resp = _run(None)
        data = resp.get("data") or {}
        token = data.get("confirmation_token")
        if token:
            resp = _run(token)
            data = resp.get("data") or {}
        ok = bool(data.get("queued")) or (resp.get("ok") is True and "confirmation_required" not in data)
        if not ok:
            err = data.get("error") or resp.get("error") or {}
            log.error("agently 发送失败: %s", err.get("message") if isinstance(err, dict) else err)
        return ok
    except Exception as e:
        log.error("agently 发送异常: %s", e)
        return False


class Mailer:
    def __init__(self, config: AppConfig, conn, sender_func=None):
        self.config = config
        self.conn = conn
        if sender_func is None:
            import functools
            self.send = functools.partial(smtp_send, sender_name=sender_name_of(config))
        else:
            self.send = sender_func

    def _channels(self) -> list[tuple[str, SmtpConfig, str]]:
        """(渠道名, 配置, 密码);凭据未配置的渠道跳过并告警(RR-05)。"""
        out = []
        for name in ("smtp_primary", "smtp_secondary"):
            cfg = getattr(self.config, name)
            if cfg is None:
                continue
            creds = secrets.load_password(name)
            if creds is None:
                log.warning("渠道 %s 未配置凭据(auth set %s),跳过", name, name)
                continue
            user, password = creds
            cfg2 = cfg
            if user and not cfg.sender:
                cfg2 = SmtpConfig(provider=cfg.provider, host=cfg.host, port=cfg.port,
                                  ssl=cfg.ssl, sender=user, receiver=cfg.receiver or user)
            out.append((name, cfg2, password))
        # 过渡通道(D-20 前):SMTP 凭据缺席且配置启用时,用 agently(v1 实测送达的账号体系)
        if not out and (self.config.raw.get("notify") or {}).get("agently_interim"):
            out.append(("agently", None, None))
        return out

    def send_notice_mail(self, subject: str, html_part: str, text_part: str) -> bool:
        """发送一封与公告无关的通知(站点告警/恢复):主通道→备援,成功一次即算送达;不走送达台账。"""
        agently_cfg = self.config.raw.get("notify") or {}
        for name, cfg, password in [c for c in self._channels() if c[0] != "agently"]:
            try:
                if self.send(cfg, password, cfg.receiver, subject, html_part, text_part):
                    return True
            except Exception as e:
                log.error("通知邮件发送异常(%s): %s", name, e)
        receiver = (agently_cfg.get("agently_receiver") or "").strip()
        if agently_cfg.get("agently_interim") and receiver:
            try:
                return bool(agently_send(receiver, subject, html_part, exe=agently_cfg.get("agently_exe")))
            except Exception as e:
                log.error("通知邮件 agently 备援异常: %s", e)
        return False

    def send_pending(self, extra_html: str = "", extra_text: str = "",
                     subject_suffix: str = "") -> tuple[str, bool, dict[str, bool]]:
        """发所有待发公告。返回 (mail_status, dual_fail, results);status ∈ sent|partial|dual_fail|no_channels|skipped。"""
        pending = repo.get_pending(self.conn)
        channels = self._channels()
        if not channels:
            log.warning("无可用邮件渠道(未配置或凭据缺失)——待发 %d 条原样保留", len(pending))
            if not pending and not extra_html:
                return "skipped", False, {}      # 本来就没有要发的
            return "no_channels", False, {}      # 有东西要发却发不出:RR-05/OPS-06 按故障处理
        if not pending and not extra_html:
            return "idle", False, {}   # 无可发内容:如实标注,不记成 sent

        site_names = {s.key: s.name for s in self.config.sites.values()}
        from .digest import build_digest
        html_part, text_part = build_digest(pending, site_names)
        if extra_html:
            html_part += extra_html
            text_part += "\n\n" + extra_text
        subject = f"bidwatch 新标 {len(pending)} 条{subject_suffix}"

        results: dict[str, bool] = {}
        agently_exe = (self.config.raw.get("notify") or {}).get("agently_exe")
        for name, cfg, password in channels:
            if name == "agently":
                receiver = (self.config.raw.get("notify") or {}).get("agently_receiver", "")
                if not receiver:
                    log.error("agently 过渡通道未配置收件人(notify.agently_receiver)")
                    results[name] = False
                    continue
                ok = False
                try:
                    ok = bool(agently_send(receiver, subject, html_part, exe=agently_exe))
                except Exception as e:
                    log.error("agently 发送异常: %s", e)
                repo.record_delivery(self.conn, [r["dedup_key"] for r in pending],
                                     name, receiver, success=ok)
                results[name] = ok
                log.info("渠道 agently: %s(%d 条)", "成功" if ok else "失败", len(pending))
                continue
            keys_all = [r["dedup_key"] for r in pending]
            todo = [r for r in pending if r["dedup_key"] not in repo.delivered_keys(
                self.conn, name, cfg.receiver)]
            if not todo and pending:
                results[name] = True    # 该渠道此前已全部送达
                continue
            ok = False
            try:
                ok = bool(self.send(cfg, password, cfg.receiver, subject, html_part, text_part))
            except Exception as e:
                log.error("渠道 %s 发送异常: %s", name, e)
                ok = False
            affected = [r["dedup_key"] for r in (todo or pending)]
            repo.record_delivery(self.conn, affected, name, cfg.receiver, success=ok)
            results[name] = ok
            log.info("渠道 %s: %s(%d 条)", name, "成功" if ok else "失败", len(affected))

        # 备援(宁重勿漏):SMTP 全失败时用 agently 把尚未送达的公告先发出去。
        # 公告仍保持待发——SMTP 修好后按台账补发(D-22 单通道 SMTP 与过渡通道并存期)。
        # 只发 agently 台账里未送达的键,避免每轮重复投递同一批公告。
        agently_cfg = self.config.raw.get("notify") or {}
        if pending and not any(results.values()) and agently_cfg.get("agently_interim"):
            receiver = (agently_cfg.get("agently_receiver") or "").strip()
            done = repo.delivered_keys(self.conn, "agently", receiver) if receiver else set()
            todo_rows = [r for r in pending if r["dedup_key"] not in done]
            todo = [r["dedup_key"] for r in todo_rows]
            if receiver and todo_rows:
                # 正文只含这次要发的公告:SMTP 故障期间每轮都有新的待发,不能把上次备援已发过的再发一遍
                if len(todo_rows) != len(pending):
                    html_part, text_part = build_digest(todo_rows, site_names)
                ok = False
                try:
                    ok = bool(agently_send(receiver, f"bidwatch 新标 {len(todo_rows)} 条" + subject_suffix,
                                         html_part, exe=agently_exe))
                except Exception as e:
                    log.error("agently 备援发送异常: %s", e)
                if ok:
                    repo.record_delivery(self.conn, todo, "agently", receiver, success=True)
                    results["_fallback_ok"] = True   # 备援送达:日报也算已发,由引擎据此记账
                log.info("agently 备援: %s(%d 条)", "成功" if ok else "失败", len(todo_rows))

        complete = [r["dedup_key"] for r in pending
                    if all(results.get(n) for n, _, _ in channels)]
        if complete:
            repo.mark_notified(self.conn, complete)

        if results.get("_fallback_ok"):
            # 主通道全失败、但备援把该发的都发出去了:公告与日报已送达,不算「双失败」;
            # 主通道坏了这件事由引擎每天提醒一次去修
            return "sent_via_fallback", False, results
        dual_fail = len(channels) > 0 and not any(results.values())
        status = "sent" if all(results.values()) else ("dual_fail" if dual_fail else "partial")
        return status, dual_fail, results
