"""搜索摘要生成：正则定位命中词，取前后各 30 个字符。"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Snippet:
    text: str
    hit_start: int
    hit_end: int


def build_snippet(
    content: str, keyword: str, before: int = 30, after: int = 30
) -> Snippet | None:
    """返回包含命中词的摘要及命中词在摘要中的起止位置。

    性能关键点：正文最长可达 2 万字符，绝不能对整段正文做正则替换。
    SQLite 已经用 FTS/LIKE 判定命中，这里只需在正文里定位关键词一次，
    然后只清理命中点前后的一小段窗口，把开销从 O(全文) 降到 O(窗口)。
    """
    if not content or not keyword:
        return None
    match = re.search(re.escape(keyword), content, flags=re.IGNORECASE)
    if match is None:
        return None
    # 在原始正文上取窗口，再只清理这一小段（不是整篇）。
    source = content[max(0, match.start() - before * 2):
                     match.end() + after * 2]
    clean = re.sub(r"\s+", " ", source).strip()
    clean_match = re.search(re.escape(keyword), clean, flags=re.IGNORECASE)
    if clean_match is None:
        return None
    start = max(0, clean_match.start() - before)
    end = min(len(clean), clean_match.end() + after)
    raw = clean[start:end]
    hit_start = clean_match.start() - start
    hit_end = clean_match.end() - start
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return Snippet(
        f"{prefix}{raw}{suffix}",
        hit_start + len(prefix),
        hit_end + len(prefix),
    )


def content_snippet(content: str, keyword: str) -> str:
    """给快捷搜索列表使用的带【】标记摘要。"""
    snippet = build_snippet(content, keyword)
    if snippet is None:
        return ""
    return (
        snippet.text[: snippet.hit_start]
        + f"【{snippet.text[snippet.hit_start:snippet.hit_end]}】"
        + snippet.text[snippet.hit_end:]
    )


def marked_snippet(record) -> str:
    """用查询层已算好的 snippet + 命中位置拼出带【】的摘要。

    快捷搜索渲染时必须用这个：record.snippet 由后台 query_page 算好，
    这里只做几次字符串切片，绝不在主线程对完整 content 再跑正则。
    """
    text = getattr(record, "snippet", "") or ""
    if not text:
        return ""
    start = getattr(record, "hit_start", -1)
    end = getattr(record, "hit_end", -1)
    if start < 0 or end <= start or end > len(text):
        return text
    return text[:start] + f"【{text[start:end]}】" + text[end:]
