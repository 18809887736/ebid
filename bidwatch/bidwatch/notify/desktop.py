"""桌面 toast(FR-31/RR-01,看门狗与邮件双失败的邮件外出口)。设计稿 §16 U4 选型待定,
当前用 PowerShell WinRT toast,best-effort:失败降级蜂鸣(winsound),再失败只留日志。"""

from __future__ import annotations

import logging
import subprocess

log = logging.getLogger("bidwatch.notify.desktop")

_PS_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;
$xml.LoadXml('<toast><visual><binding template="ToastText02"><text id="1">BIDWATCH</text><text id="2">BODY</text></binding></visual></toast>');
$toast = New-Object Windows.UI.Notifications.ToastNotification($xml);
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('bidwatch').Show($toast);
"""


def notify(title: str, body: str) -> bool:
    """best-effort 桌面提醒;绝不抛异常(看门狗不能因提醒挂掉)。"""
    safe = (body or "").replace("&", "&amp;").replace("<", "&lt;").replace("'", "''")
    ps = _PS_TOAST.replace("BODY", safe[:180])
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=20,
        )
        if proc.returncode == 0:
            log.info("桌面通知已发: %s", title)
            return True
    except Exception as e:
        log.debug("toast 失败: %s", e)
    try:
        import winsound
        for _ in range(3):
            winsound.Beep(1000, 300)
        return True
    except Exception:
        log.error("桌面通知失败(含蜂鸣降级): %s", title)
        return False
