"""词库两级匹配(FR-17~25,设计稿 §7.2)。

语义:排除词先行(FR-17)→ 标题含任一核心词即命中(FR-18,宁可误报)→ 标题未命中
但命中批次穿透词 → 引擎取正文后调用 match_with_content 二次匹配(FR-19)。
不区分大小写;记录命中词与位置(FR-24)。适配器不做匹配(FR-09),本模块是唯一裁判。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class MatchResult:
    matched: bool
    matched_by: str | None = None      # FR-24:"词|标题" 或 "词|正文"
    penetrate_trigger: str | None = None  # 触发正文穿透的批次词(FR-19)
    excluded_by: str | None = None     # FR-17 排除词(可追溯,RR-06)

    @property
    def need_penetration(self) -> bool:
        return not self.matched and self.penetrate_trigger is not None


class KeywordMatcher:
    def __init__(self, include: list[str], batch_penetrate: list[str] | None = None,
                 exclude: list[str] | None = None):
        self.include = [self._norm(w) for w in include if str(w).strip()]
        self.batch_penetrate = [self._norm(w) for w in (batch_penetrate or []) if str(w).strip()]
        self.exclude = [self._norm(w) for w in (exclude or []) if str(w).strip()]

    @staticmethod
    def _norm(text: str) -> str:
        """匹配前的归一化:全半角与兼容字符统一(NFKC)后再转小写——「ＡＶＣ」能匹配「AVC」(FR-25)。"""
        return unicodedata.normalize("NFKC", text or "").lower()

    def _hit(self, words: list[str], text: str) -> str | None:
        low = self._norm(text)
        for w in words:
            if w and w in low:
                return w
        return None

    def classify_title(self, title: str) -> MatchResult:
        """只看标题:命中核心词 / 触发穿透 / 未命中 / 被排除。"""
        ex = self._hit(self.exclude, title)
        if ex:
            return MatchResult(matched=False, excluded_by=ex)
        inc = self._hit(self.include, title)
        if inc:
            return MatchResult(matched=True, matched_by=f"{inc}|标题")
        pen = self._hit(self.batch_penetrate, title)
        if pen:
            return MatchResult(matched=False, penetrate_trigger=pen)
        return MatchResult(matched=False)

    def match_with_content(self, title: str, content: str | None) -> MatchResult:
        """标题 + 正文合并判定(批次穿透后的二次匹配)。排除词全局生效。

        正文已取且未命中 → 最终未命中(清掉穿透标记,由引擎写入负缓存,FR-21)。
        """
        base = self.classify_title(title)
        if base.matched or base.excluded_by:
            return base
        if content:
            inc = self._hit(self.include, content)
            if inc:
                return MatchResult(matched=True, matched_by=f"{inc}|正文")
            return MatchResult(matched=False)
        return base
