"""时间范围解析（CONTRACT §7.2）。

以运行当天 `today` 为基准（优先取演示库 demo_meta.as_of_date）。
SQL 谓词统一半开区间：[start 00:00:00, end+1天 00:00:00)。
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any

from .. import storage

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_QUALIFIED_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")

TIME_RANGE_TYPES = ("last_month", "this_month", "this_year", "last_n_months", "custom")


def get_as_of_date() -> date:
    """取演示库 demo_meta.as_of_date 作为 today 基准；不可用时回退系统当天。"""
    try:
        con = storage.get_demo_conn(read_only=True)
        try:
            row = con.execute("SELECT value FROM demo_meta WHERE key = 'as_of_date'").fetchone()
        finally:
            con.close()
        if row and row[0]:
            raw = str(row[0]).strip()[:10]
            if _DATE_RE.match(raw):
                return date.fromisoformat(raw)
    except Exception:
        pass
    return date.today()


def add_months(d: date, months: int) -> date:
    """按月加减，日取不超过目标月最大天数。"""
    total = d.year * 12 + (d.month - 1) + int(months)
    year, month0 = divmod(total, 12)
    month = month0 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    start_month = 3 * (quarter - 1) + 1
    end_month = start_month + 2
    return date(year, start_month, 1), date(year, end_month, calendar.monthrange(year, end_month)[1])


def _parse_iso_date(value: Any, label: str = "日期") -> date:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValueError(f"{label}格式非法：{value!r}（应为 YYYY-MM-DD）")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"{label}不是合法日期：{value!r}") from exc


def resolve_time_range(time_range: dict | None, today: date | None = None) -> tuple[str, str] | None:
    """把 QueryPlan.time_range 解析为 (start, end) 闭区间 ISO 日期字符串。

    - time_range 为 None → 返回 None（全量，不限时间）；
    - 结构或参数非法抛 ValueError。
    """
    if time_range is None:
        return None
    if not isinstance(time_range, dict):
        raise ValueError("time_range 必须是对象或 null")
    base = today or get_as_of_date()

    rtype = time_range.get("type")
    if not rtype and ("start" in time_range or "end" in time_range):
        rtype = "custom"
    if not isinstance(rtype, str) or rtype not in TIME_RANGE_TYPES:
        raise ValueError(f"不支持的时间范围类型：{rtype!r}")

    if rtype == "last_month":
        first_this = date(base.year, base.month, 1)
        prev_last = first_this - timedelta(days=1)
        start, end = month_bounds(prev_last.year, prev_last.month)
    elif rtype == "this_month":
        start = date(base.year, base.month, 1)
        end = base
    elif rtype == "this_year":
        start = date(base.year, 1, 1)
        end = base
    elif rtype == "last_n_months":
        n = time_range.get("n")
        if isinstance(n, bool) or not isinstance(n, int) or not (1 <= n <= 24):
            raise ValueError("last_n_months 的 n 必须是 1~24 的整数")
        start = add_months(date(base.year, base.month, 1), -(n - 1))
        end = base
    else:  # custom
        start_d = _parse_iso_date(time_range.get("start"), "开始日期")
        end_d = _parse_iso_date(time_range.get("end"), "结束日期")
        if start_d > end_d:
            raise ValueError(f"开始日期不能晚于结束日期（{start_d.isoformat()} > {end_d.isoformat()}）")
        return start_d.isoformat(), end_d.isoformat()

    if start > end:
        # this_month / this_year / last_n_months 下 base 恒 >= start，此分支仅为防御
        return end.isoformat(), start.isoformat()
    return start.isoformat(), end.isoformat()


def canonical_time_range(time_range: dict | None) -> dict | None:
    """规范化 time_range 结构（省略 type 的 {start,end} 等价于 custom）。"""
    if time_range is None:
        return None
    if not isinstance(time_range, dict):
        raise ValueError("time_range 必须是对象或 null")
    rtype = time_range.get("type")
    if not rtype and ("start" in time_range or "end" in time_range):
        rtype = "custom"
    if not isinstance(rtype, str) or rtype not in TIME_RANGE_TYPES:
        raise ValueError(f"不支持的时间范围类型：{rtype!r}")
    if rtype == "last_n_months":
        return {"type": "last_n_months", "n": time_range.get("n")}
    if rtype == "custom":
        return {"type": "custom", "start": time_range.get("start"), "end": time_range.get("end")}
    return {"type": rtype}


def sql_time_predicate(time_field: str, time_range: dict | None, today: date | None = None) -> str | None:
    """生成 §7.2 半开区间时间谓词；time_range 为 None 返回 None。"""
    bounds = resolve_time_range(time_range, today=today)
    if bounds is None:
        return None
    if not isinstance(time_field, str) or not _QUALIFIED_RE.match(time_field):
        raise ValueError(f"时间字段非法：{time_field!r}")
    start_s, end_s = bounds
    start_d = date.fromisoformat(start_s)
    end_d = date.fromisoformat(end_s)
    next_day = end_d + timedelta(days=1)
    return (
        f"{time_field} >= TIMESTAMP '{start_d.isoformat()} 00:00:00' "
        f"AND {time_field} < TIMESTAMP '{next_day.isoformat()} 00:00:00'"
    )


def describe_time_range(time_range: dict | None, today: date | None = None) -> str:
    """中文时间范围描述，用于答案 summary（如「上个月（2026-11-01 至 2026-11-30）」）。"""
    if time_range is None:
        return "全部时间"
    bounds = resolve_time_range(time_range, today=today)
    if bounds is None:
        return "全部时间"
    start_s, end_s = bounds
    rtype = time_range.get("type")
    if not rtype and ("start" in time_range or "end" in time_range):
        rtype = "custom"
    if rtype == "last_month":
        label = "上个月"
    elif rtype == "this_month":
        label = "本月"
    elif rtype == "this_year":
        label = "今年"
    elif rtype == "last_n_months":
        label = f"最近{time_range.get('n')}个月"
    else:
        label = ""
    if label:
        return f"{label}（{start_s} 至 {end_s}）"
    return f"{start_s} 至 {end_s}"
