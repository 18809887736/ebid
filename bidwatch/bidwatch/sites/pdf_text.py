"""PDF 正文提取(PyMuPDF):供公告正文放在 PDF 附件里的站点使用(犀维)。

没装 PyMuPDF 时返回 None——调用方只用结构化字段继续判断,并在日志里说明。
"""

from __future__ import annotations

import re

_MAGIC = b"%PDF"


def _fitz():
    """PyMuPDF 的导入入口:新版包名是 pymupdf(`import fitz` 已标记弃用),旧版只有 fitz。"""
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz
        return fitz


def pdf_lib_available() -> bool:
    try:
        _fitz()
        return True
    except ImportError:
        return False


def raw_and_compact(raw: str, max_chars: int = 20000) -> str | None:
    """「原文」+ 换行 + "[无空白版]" + 换行 +「去掉所有空白的版本」。

    页面与 PDF 抽出的文字常在汉字与数字之间插入空格、在标题中间换行,甚至逐字加空格;
    关键词匹配是子串匹配,去空白的那一份保证跨空格、跨行的词也能命中。没有文字返回 None。
    """
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw).strip()
    compact = re.sub(r"\s+", "", raw)
    if not compact:
        return None
    return f"{raw[:max_chars]}\n[无空白版]\n{compact[:max_chars]}"


def extract_pdf_text(data: bytes, max_pages: int = 8, max_chars: int = 20000) -> str | None:
    """PDF 字节 → 文本,形如「原文」+ 换行 + "[无空白版]" + 换行 +「去掉所有空白的版本」。

    PDF 抽出的文字常在汉字与数字之间插入空格,甚至逐字加空格;关键词匹配是子串匹配,
    去空白的那一份保证跨空格的词也能命中。扫描件(没有文字层)返回 None。
    """
    if not data or data[:4] != _MAGIC:
        return None
    try:
        fitz = _fitz()
    except ImportError:
        return None
    try:
        doc = fitz.open(stream=data, filetype="pdf")
        raw = "".join(doc[i].get_text() for i in range(min(doc.page_count, max(max_pages, 1))))
    except Exception:
        return None
    # 没有文字层(扫描件或图片型公告)时返回 None
    return raw_and_compact(raw, max_chars)
