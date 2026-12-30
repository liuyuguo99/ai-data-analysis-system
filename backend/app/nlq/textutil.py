"""NLQ 文本处理工具：规范化、掩码、中文数字转换、数字一致性校验。"""
from __future__ import annotations

import re
from typing import Iterable

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

MASK_CHAR = "□"


def normalize_text(text: str) -> str:
    """去空白并转小写，便于中文问句匹配（保留原长度以外的匹配定位）。"""
    if not text:
        return ""
    return re.sub(r"\s+", "", str(text)).lower()


def mask_spans(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """用占位符遮住已匹配区间（保持字符串长度不变，便于继续定位）。"""
    chars = list(text)
    n = len(chars)
    for start, end in spans:
        s = max(0, int(start))
        e = min(n, int(end))
        for i in range(s, e):
            chars[i] = MASK_CHAR
    return "".join(chars)


def find_all(text: str, needle: str) -> list[int]:
    """返回 needle 在 text 中所有出现位置（允许重叠）。"""
    if not needle:
        return []
    positions: list[int] = []
    start = 0
    while True:
        idx = text.find(needle, start)
        if idx < 0:
            break
        positions.append(idx)
        start = idx + 1
    return positions


def cn_to_int(text: str) -> int | None:
    """把阿拉伯数字或中文数字（一~九百九十九）转为 int；不合法返回 None。"""
    s = str(text or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    section = 0
    number = 0
    seen = False
    for ch in s:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
            seen = True
        elif ch == "十":
            section += (number or 1) * 10
            number = 0
            seen = True
        elif ch == "百":
            section += (number or 1) * 100
            number = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return section + number


def number_tokens(text: str) -> list[str]:
    """提取文本中的数字 token（用于校验 LLM 改写摘要时数字一致）。"""
    return re.findall(r"\d+(?:\.\d+)?", text or "")


def first_sentence(text: str, max_len: int = 80) -> str:
    """取中文文本第一句并截断。"""
    s = (text or "").strip()
    if not s:
        return ""
    for sep in ("。", "；", "\n"):
        idx = s.find(sep)
        if 0 <= idx:
            s = s[: idx + 1] if sep == "。" else s[:idx]
            break
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s


def is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)
