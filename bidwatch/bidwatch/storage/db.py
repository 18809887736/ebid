from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key TEXT UNIQUE NOT NULL,
  site TEXT NOT NULL,
  notice_type TEXT NOT NULL,
  native_id TEXT,
  title TEXT NOT NULL,
  url TEXT NOT NULL,
  pub_date TEXT,
  deadline TEXT,
  purchaser TEXT,
  project_no TEXT,                  -- 项目/招标编号(DATA-02)
  channel TEXT,                     -- 采集通道:列表页 / 接口列表 / 站内搜索 / 静态帧(DATA-02)
  search_hit INTEGER DEFAULT 0,
  matched_by TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | notified | baselined
  deadline_flag INTEGER DEFAULT 0,
  first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  notified_at TEXT,
  content TEXT
);
CREATE INDEX IF NOT EXISTS idx_notices_status ON notices(status);

CREATE TABLE IF NOT EXISTS deliveries (
  dedup_key TEXT NOT NULL,
  channel TEXT NOT NULL,
  recipient_hash TEXT NOT NULL,
  success INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (dedup_key, channel, recipient_hash)
);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  trigger TEXT NOT NULL,            -- scheduled | manual | watchdog
  slot TEXT,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  exit_code INTEGER,
  new_hits INTEGER DEFAULT 0,
  mail_status TEXT,
  version TEXT,
  sites_json TEXT
);

CREATE TABLE IF NOT EXISTS site_runs (
  run_id TEXT NOT NULL,
  site TEXT NOT NULL,
  ok INTEGER NOT NULL,
  scanned INTEGER DEFAULT 0,
  matched INTEGER DEFAULT 0,
  new INTEGER DEFAULT 0,
  status TEXT,                      -- ok | blocked | error | empty | partial
  error TEXT,
  window_start TEXT,
  pages INTEGER,
  stop_reason TEXT,                 -- 翻页停止原因:翻完 / 增量停止 / 页数上限(N) / 请求失败
  PRIMARY KEY (run_id, site)
);

CREATE TABLE IF NOT EXISTS slots (
  day TEXT NOT NULL,
  slot TEXT NOT NULL,
  done_at TEXT,
  run_id TEXT,
  PRIMARY KEY (day, slot)
);

CREATE TABLE IF NOT EXISTS negcache (
  site TEXT NOT NULL,
  native_id TEXT NOT NULL,
  tried_at TEXT NOT NULL,
  reason TEXT,
  vocab_hash TEXT,                 -- 判定时所用核心词库的指纹;词库变了旧记录自动失效
  PRIMARY KEY (site, native_id)
);

CREATE TABLE IF NOT EXISTS site_health (
  site TEXT PRIMARY KEY,
  consec_fail INTEGER DEFAULT 0,
  last_ok_at TEXT,
  last_alert_at TEXT,
  last_alert_kind TEXT,
  window_start TEXT
);

CREATE TABLE IF NOT EXISTS scan_seen (
  site TEXT NOT NULL,
  fp TEXT NOT NULL,
  day TEXT NOT NULL,
  PRIMARY KEY (site, fp)
);

CREATE TABLE IF NOT EXISTS scanned_titles (
  site TEXT NOT NULL,
  native_id TEXT NOT NULL,           -- 站内标识;按它去重(门户类站点所有公告的链接是同一个入口页,不能按链接去重)
  url TEXT,
  title TEXT NOT NULL,
  pub_date TEXT,
  channel TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  PRIMARY KEY (site, native_id)
);
CREATE INDEX IF NOT EXISTS idx_scanned_titles_last_seen ON scanned_titles(last_seen);

CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row  # 列名取值(watchdog/repo 依赖)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_MIGRATIONS = (
    "ALTER TABLE site_runs ADD COLUMN stop_reason TEXT",   # 翻页停止原因(FR-16、DATA-03)
    "ALTER TABLE notices ADD COLUMN project_no TEXT",      # 项目/招标编号(DATA-02)
    "ALTER TABLE notices ADD COLUMN channel TEXT",         # 采集通道(DATA-02)
    "DROP TABLE IF EXISTS seen_titles",   # 词库预演素材表的旧版(按链接去重,已由 scanned_titles 取代)
    "ALTER TABLE negcache ADD COLUMN vocab_hash TEXT",   # 负缓存带词库指纹
)


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    for statement in _MIGRATIONS:   # 旧库补列;已加过时报重复列,忽略
        try:
            conn.execute(statement)
        except sqlite3.OperationalError:
            pass
    conn.commit()
