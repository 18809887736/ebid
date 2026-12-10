"""时间字段归一化(DATA-25):毫秒时间戳或字符串 → ISO;日期取前 10 位。cweme/cdt_portal/sgcc 共用。"""

from __future__ import annotations

from datetime import datetime

_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y%m%d")


def norm_time(v) -> str | None:
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(v / 1000).isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            return None
    s = str(v).strip()
    for fmt in _FORMATS:
        try:
            return datetime.strptime(s, fmt).isoformat(timespec="seconds")
        except ValueError:
            continue
    return s or None


def norm_date(v) -> str | None:
    iso = norm_time(v)
    return iso[:10] if iso else None
