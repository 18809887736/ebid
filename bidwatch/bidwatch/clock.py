"""当前时间(NFR-23):逻辑模块一律从这里取时间,测试可以注入固定时间来验证跨天与时间窗。

没有「测试开关」这种环境变量——生产环境里不存在可被读到的测试入口;测试通过 monkeypatch 替换本函数。
"""

from __future__ import annotations

from datetime import datetime


def now() -> datetime:
    return datetime.now()


def today() -> str:
    return now().strftime("%Y-%m-%d")
