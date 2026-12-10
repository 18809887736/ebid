"""双通道失败落盘待发(FR-31/DATA-13):runtime/spool/YYYYMMDD-HHMM.json,公告不丢。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from .. import paths

log = logging.getLogger("bidwatch.notify.spool")


def write_spool(pending_rows: list, channel_results: dict[str, bool]) -> Path:
    paths.ensure_runtime_dirs()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    p = paths.SPOOL_DIR / f"{stamp}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "reason": "邮件双通道失败,待发公告落盘(恢复后引擎下一轮自动补发)",
        "channels": channel_results,
        "pending": [
            {"site": r["site"], "title": r["title"], "url": r["url"],
             "pub_date": r["pub_date"], "deadline": r["deadline"]}
            for r in pending_rows
        ],
    }
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log.warning("双通道失败,已落盘 %d 条待发: %s", len(pending_rows), p.name)
    return p
