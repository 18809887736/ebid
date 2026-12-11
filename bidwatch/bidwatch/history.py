"""只读检索历史公告 + CSV 导出(OPS-11)与词库预演(OPS-11/Q-11)。

数据库一律以只读 URI 打开(mode=ro),工具不写库(桌面工具红线,借鉴 BidMonitor desktop_tools)。
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from . import paths
from .matcher import KeywordMatcher


def _ro_conn(db_path: Path | None = None) -> sqlite3.Connection:
    p = Path(db_path or paths.DB_PATH).resolve()
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def query_notices(db_path: Path | None = None, *, kw: str = "", site: str = "",
                  status: str = "", days: int | None = None,
                  limit: int = 50) -> list[sqlite3.Row]:
    conn = _ro_conn(db_path)
    clauses, args = ["1=1"], []
    if kw:
        for term in kw.split():
            clauses.append("(title LIKE ? OR content LIKE ? OR matched_by LIKE ?)")
            args += [f"%{term}%"] * 3
    if site:
        clauses.append("site = ?")
        args.append(site)
    if status in ("pending", "notified", "baselined", "gray"):
        clauses.append("status = ?")
        args.append(status)
    if days:
        clauses.append("first_seen >= datetime('now', ?)")
        args.append(f"-{int(days)} days")
    sql = "SELECT * FROM notices WHERE " + " AND ".join(clauses) + \
        " ORDER BY first_seen DESC LIMIT ?"
    rows = conn.execute(sql, (*args, int(limit))).fetchall()
    conn.close()
    return rows


def export_csv(rows: list[sqlite3.Row], out_path: Path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["site", "notice_type", "title", "url", "pub_date", "deadline",
            "matched_by", "status", "first_seen"]
    with out_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
    return out_path


def print_history(rows: list[sqlite3.Row]) -> None:
    if not rows:
        print("(无匹配记录)")
        return
    for r in rows:
        flag = " [截止变更]" if r["deadline_flag"] else ""
        print(f"[{r['status']:>9}] {r['site']} | {r['notice_type']} | {r['pub_date'] or '-'} | "
              f"{str(r['title'])[:52]}{flag}")
        print(f"            {r['url'][:100]}  命中: {r['matched_by'] or '-'}")
    print(f"共 {len(rows)} 条")


def preview_vocab(db_path: Path | None = None, days: int = 7, include: list[str] | None = None,
                  batch_penetrate: list[str] | None = None, exclude: list[str] | None = None) -> int:
    """词库预演(OPS-11/Q-11):对最近 N 天已采集公告按当前词库重新判定,显示命中词/穿透触发。"""
    from .config import load_config
    try:
        cfg = load_config(paths.CONFIG_PATH)
        include = include if include is not None else cfg.include
        batch_penetrate = batch_penetrate if batch_penetrate is not None else cfg.batch_penetrate
        exclude = exclude if exclude is not None else cfg.exclude
    except Exception:
        include = include or []
    if not include:
        print("词库 include 为空,无法预演")
        return 2
    matcher = KeywordMatcher(include, batch_penetrate, exclude)
    rows = query_notices(db_path, days=days, limit=500)
    if not rows:
        print(f"最近 {days} 天库内无公告——先跑一轮采集(python -m bidwatch run --site <站>)再预演")
        return 2
    hit = pen = miss = ex = 0
    for r in rows:
        result = matcher.classify_title(str(r["title"]))
        if result.excluded_by:
            ex += 1
            print(f"  [排除·{result.excluded_by}] {str(r['title'])[:60]}")
        elif result.matched:
            hit += 1
            print(f"  [命中·{result.matched_by}] {str(r['title'])[:60]}")
        elif result.need_penetration:
            pen += 1
            print(f"  [穿透·{result.penetrate_trigger}] {str(r['title'])[:60]}"
                  + ("  (库内有正文,可二次判定)" if r["content"] else "  (无正文)"))
        else:
            miss += 1
    print(f"\n预演结果({len(rows)} 条, 最近 {days} 天): 命中 {hit} | 待穿透 {pen} | 排除 {ex} | 未命中 {miss}")
    print("调整词库请编辑 bidwatch/config.yaml(改完即生效,FR-23)")
    return 0
