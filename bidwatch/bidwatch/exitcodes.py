"""退出码契约(FR-40):0 正常 / 2 站点告警或配置错误 / 3 邮件双通道失败 / 4 等锁顺延;并存取最严重(3>2>4)。"""

OK = 0
ALERT = 2
MAIL = 3
LOCK = 4

_SEVERITY = {OK: 0, LOCK: 1, ALERT: 2, MAIL: 3}


def worst(*codes: int) -> int:
    """多个并存时取最严重(设计稿 §3.2)。"""
    return max(codes, key=lambda c: _SEVERITY.get(c, _SEVERITY[ALERT]))
