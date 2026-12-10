"""日志:滚动文件(FR-38,5MB×3 不无限增长)+ 控制台。"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from . import paths

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    paths.ensure_runtime_dirs()
    root = logging.getLogger("bidwatch")
    if root.handlers:  # 幂等:重复调用不叠加 handler
        return root
    root.setLevel(level)
    file_handler = RotatingFileHandler(
        paths.LOG_DIR / "bidwatch.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    console = logging.StreamHandler()
    for h in (file_handler, console):
        h.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(h)
    return root
