"""只读检索历史公告 + CSV 导出(OPS-11)与词库预演(OPS-11/Q-11)。

数据库一律以只读 URI 打开(mode=ro),工具不写库(桌面工具红线,借鉴 BidMonitor desktop_tools)。
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from . import paths
from .matcher import KeywordMatcher


class DatabaseMissing(RuntimeError):
    """库文件还不存在(新装、换了机器或还没跑过一轮)。只读工具不建库,给出下一步提示而不是抛 Traceback。"""


def _ro_conn(db_path: Path | None = None) -> sqlite3.Connection:
    p = Path(db_path or paths.DB_PATH).resolve()
    if not p.is_file():
        raise DatabaseMissing(f"还没有数据库: {p}\n先跑一轮( bw run )生成数据后再查看。")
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
                  batch_penetrate: list[str] | None = None, exclude: list[str] | None = None,
                  show: int = 30) -> int:
    """词库预演(OPS-11、Q-11):对最近 N 天**扫描到的全部公告标题**(含未命中的)按给定词库重新判定。

    不传词库就用 config.yaml 里的现词库——所以「改词库前」的用法是:先临时传入想试的词,
    或改好 config 再运行。输出四类计数:命中、待穿透(标题只含概括词)、排除、未命中,并列出前三类。
    数据库以只读方式打开。
    """
    from .config import load_config
    from .matcher import KeywordMatcher
    from .storage import repo

    try:
        cfg = load_config(paths.CONFIG_PATH)
        include = include if include is not None else cfg.include
        batch_penetrate = batch_penetrate if batch_penetrate is not None else cfg.batch_penetrate
        exclude = exclude if exclude is not None else cfg.exclude
        site_names = {s.key: s.name for s in cfg.sites.values()}
    except Exception as e:
        if include is None:
            print(f"配置读取失败,也没有传入词库: {e}")
            return 2
        include = include or []
        batch_penetrate = batch_penetrate or []
        exclude = exclude if exclude is not None else []
        site_names = {}
    if not include:
        print("词库 include 为空,无法预演")
        return 2
    matcher = KeywordMatcher(include, batch_penetrate, exclude)
    try:
        conn = _ro_conn(db_path)
    except DatabaseMissing as e:
        print(e)
        return 2
    try:
        rows = repo.seen_titles_recent(conn, days)
    finally:
        conn.close()
    if not rows:
        print(f"最近 {days} 天还没有扫描记录——先跑一轮( bw run )再预演。")
        return 2

    hits: list[tuple[str, str, str]] = []
    pens: list[tuple[str, str, str]] = []
    exs: list[tuple[str, str, str]] = []
    miss = 0
    for r in rows:
        res = matcher.classify_title(str(r["title"]))
        site = site_names.get(r["site"], r["site"])
        if res.excluded_by:
            exs.append((res.excluded_by, site, str(r["title"])))
        elif res.matched:
            hits.append((res.matched_by.split("|")[0], site, str(r["title"])))
        elif res.need_penetration:
            pens.append((res.penetrate_trigger or "", site, str(r["title"])))
        else:
            miss += 1

    print(f"词库预演:最近 {days} 天扫描到的 {len(rows)} 条公告(含未命中)")
    print(f"  核心词 {len(matcher.include)} 个、穿透词 {len(matcher.batch_penetrate)} 个、排除词 {len(matcher.exclude)} 个")
    print(f"  结果: 标题命中 {len(hits)} | 待穿透 {len(pens)} | 被排除 {len(exs)} | 未命中 {miss}")
    for title_text, items in (("标题命中", hits), ("待穿透(标题只含概括词,要看正文)", pens), ("被排除词挡掉", exs)):
        print(f"\n【{title_text}】共 {len(items)} 条" + (f",列出前 {min(show, len(items))} 条" if len(items) > show else ""))
        for word, site, title in items[:show]:
            print(f"  [{word}] {site} | {title[:52]}")
    print("\n改词库请编辑 config.yaml 的 keywords(改完下一轮生效);"
          "也可以用 --include / --exclude 直接传入想试的词,不动配置。")
    return 0
