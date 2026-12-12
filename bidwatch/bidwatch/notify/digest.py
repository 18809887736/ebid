"""邮件正文构建(FR-26 汇总 / FR-32 日报 / FR-36 内容安全)。

内容安全顺序(FR-36):标题先还原 HTML 实体 → 截断 → 再转义;链接仅允许 http/https。
"""

from __future__ import annotations

import html
import shutil
import sqlite3
from datetime import datetime

MAX_TITLE = 80


def _col(row, name: str):
    """取行的某个可选列:旧库或查询结果里没有这一列时返回 None。"""
    try:
        return row[name]
    except (IndexError, KeyError):
        return None


def safe_title(raw: str) -> str:
    """FR-36:还原实体 → 截断 → 转义。"""
    t = html.unescape(str(raw or ""))
    t = t[:MAX_TITLE] + ("…" if len(t) > MAX_TITLE else "")
    return html.escape(t, quote=True)


def safe_url(raw: str) -> str:
    u = str(raw or "").strip()
    if not (u.lower().startswith("http://") or u.lower().startswith("https://")):
        return ""
    return html.escape(u, quote=True)


def build_digest(rows: list[sqlite3.Row], site_names: dict[str, str] | None = None) -> tuple[str, str]:
    """汇总邮件(FR-26):每条含平台、类型、标题(可点击)、发布日期、截止时间、命中词、截止变更;
    有招标人、项目编号时一并给出(DATA-02)。"""
    site_names = site_names or {}
    items_html: list[str] = []
    items_text: list[str] = []
    for r in rows:
        title = safe_title(r["title"])
        url = safe_url(r["url"])
        platform = html.escape(site_names.get(r["site"], r["site"]))
        link = f'<a href="{url}">{title}</a>' if url else title
        flag = "<b>【截止变更】</b> " if r["deadline_flag"] else ""
        extra = [(label, _col(r, column)) for label, column in
                 (("招标人", "purchaser"), ("编号", "project_no"))]
        extra = [(label, html.escape(str(value))) for label, value in extra if value]
        extra_html = "".join(f"<p>{label}: {value}</p>" for label, value in extra)
        extra_text = " ".join(f"{label}: {value}" for label, value in extra)
        items_html.append(
            f'<div style="border:1px solid #ddd;padding:10px;margin:10px 0;">'
            f"<p><b>{flag}{link}</b></p>"
            f"<p>{platform} | {html.escape(str(r['notice_type']))} | "
            f"发布: {html.escape(str(r['pub_date'] or 'N/A'))} | "
            f"截止: {html.escape(str(r['deadline'] or 'N/A'))} | "
            f"命中: {html.escape(str(r['matched_by'] or ''))}</p>"
            f"{extra_html}</div>"
        )
        items_text.append(
            f"- {r['title']}\n  平台: {r['site']} 类型: {r['notice_type']} 发布: {r['pub_date'] or 'N/A'} "
            f"截止: {r['deadline'] or 'N/A'} 命中: {r['matched_by'] or ''}"
            + (f" {extra_text}" if extra_text else "") + f"\n  {r['url']}"
        )
    stamp = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
    html_part = ("<h2>bidwatch 新标汇总</h2>"
                 f"<p>共 {len(rows)} 条 | {stamp}</p><hr>" + "".join(items_html))
    text_part = f"bidwatch 新标汇总 共 {len(rows)} 条 {stamp}\n\n" + "\n".join(items_text)
    return html_part, text_part


def build_daily_report(conn: sqlite3.Connection, today: str) -> tuple[str, str]:
    """日报(FR-32):各站扫描/命中/异常、待发积压、磁盘余量——没有新公告也发。"""
    site_lines: list[str] = []
    rows = conn.execute(
        """SELECT s.site, s.scanned, s.matched, s.new, s.status, s.error
           FROM site_runs s JOIN runs r ON r.run_id = s.run_id
           WHERE substr(r.started_at, 1, 10) = ?
           GROUP BY s.site""", (today,)).fetchall()
    for r in rows:
        mark = "" if r["status"] in ("ok", "empty") else f' ⚠ {r["status"]}: {str(r["error"] or "")[:60]}'
        site_lines.append(f"<li>{html.escape(r['site'])}: 扫描 {r['scanned']}, 命中 {r['matched']}, "
                          f"新 {r['new']}{html.escape(mark)}</li>")
    if not site_lines:
        site_lines.append("<li>今日暂无站点记录</li>")
    backlog = conn.execute("SELECT COUNT(*) FROM notices WHERE status='pending'").fetchone()[0]
    try:
        free_gb = shutil.disk_usage("C:").free / 1024 ** 3
        disk = f"{free_gb:.1f} GB"
    except Exception:
        disk = "未知"
    version = conn.execute("SELECT version FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    from ..watchdog import HEARTBEAT_MAX_AGE, heartbeat_age, heartbeat_text
    age = heartbeat_age()
    if age is None or age > HEARTBEAT_MAX_AGE:
        watchdog_line = ("⚠ 看门狗从未运行" if age is None else f"⚠ 看门狗 {heartbeat_text()}运行过,已超时")
    else:
        watchdog_line = f"看门狗 {heartbeat_text()}运行过"
    html_part = (f"<h2>bidwatch 日报 {today}</h2><ul>" + "".join(site_lines) + "</ul>"
                 f"<p>待发积压: {backlog} 条 | 磁盘余量: {disk} | "
                 f"版本: {html.escape(str(version[0] if version else '?'))}</p>"
                 f"<p>{html.escape(watchdog_line)}</p>")
    text_part = (f"bidwatch 日报 {today}\n" + "\n".join(
        str(r["site"]) + " 扫" + str(r["scanned"]) + " 命中" + str(r["matched"]) + " 新" + str(r["new"])
        for r in rows) + f"\n待发积压: {backlog} 磁盘余量: {disk}\n{watchdog_line}")
    return html_part, text_part
