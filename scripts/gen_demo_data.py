#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""政务政务服务合成演示库生成器（B0）。

声明：本脚本生成的全部数据（区县、部门、事项、办件、环节、评价）均为程序合成的
虚构数据，不包含任何真实单位名称、个人姓名、证件号、手机号或真实业务数据，
仅用于「AI 数据分析系统」的本地演示与验收。

用法：
    python scripts/gen_demo_data.py                      # 默认 as-of=当天, seed=42, 覆盖 data/demo.duckdb
    python scripts/gen_demo_data.py --as-of 2026-12-30 --seed 42 --out data/demo.duckdb
    python scripts/gen_demo_data.py --csv                # 额外导出 CSV 到 data/csv/

输出：
    data/demo.duckdb            演示库（生成物，.gitignore 排除）
    data/demo_faults.json       植入的 18 个已知数据质量问题故障清单（入库）
    data/seed_health_rules.json 25 条默认体检规则（入库，B1 启动时用于种子化 health_rules）
    data/csv/*.csv              （仅 --csv 时）各表 CSV 导出
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time as _time
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

try:
    import duckdb
except ImportError:  # pragma: no cover
    print("缺少依赖 duckdb，请先激活项目虚拟环境并安装依赖（见 README.md 快速开始）", file=sys.stderr)
    raise

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = "1.0"
GENERATOR_VERSION = "0.1.0"
DISCLAIMER = (
    "本演示库全部为合成数据：区县、部门、事项、办件、环节与评价记录均为程序虚构生成，"
    "不包含任何真实单位名称、个人姓名、证件号、手机号或真实业务数据。"
)

# ---------------------------------------------------------------------------
# 虚构维表定义
# ---------------------------------------------------------------------------

# (region_code, region_name, region_type, weight) —— 市名统一虚构为「云川市」
CITY_NAME = "云川市"
REGIONS = [
    ("QC01", "云河区", "市辖区", 0.17),
    ("QC02", "青禾区", "市辖区", 0.15),
    ("QC03", "星澜区", "市辖区", 0.14),
    ("QC04", "栖溪区", "市辖区", 0.12),
    ("QC05", "望川区", "市辖区", 0.11),
    ("QC06", "松泉区", "市辖区", 0.09),
    ("XQ01", "青岚县", "县", 0.12),
    ("XQ02", "云岭县", "县", 0.10),
]

# (dept_code, dept_name, dept_group, weight, overdue_rate, legal_person_prob)
DEPARTMENTS = [
    ("BM01", "市场准入科", "审批服务一组", 0.18, 0.045, 0.25),
    ("BM02", "项目服务科", "审批服务一组", 0.13, 0.075, 0.80),
    ("BM03", "社会事务科", "审批服务一组", 0.13, 0.060, 0.20),
    ("BM04", "规划建设科", "审批服务二组", 0.11, 0.080, 0.70),
    ("BM05", "交通城管科", "审批服务二组", 0.10, 0.065, 0.50),
    ("BM06", "农林水利科", "审批服务二组", 0.08, 0.070, 0.50),
    ("BM07", "文教卫生科", "审批服务一组", 0.12, 0.055, 0.20),
    ("BM08", "公共资源交易科", "交易服务组", 0.06, 0.035, 0.75),
    ("BM09", "应急管理科", "审批服务二组", 0.04, 0.085, 0.75),
    ("BM10", "综合审批科", "综合服务组", 0.05, 0.040, 0.02),
]

# 每个部门的事项：(item_name, item_type, legal_days, promised_days, fee_standard)
ITEMS_BY_DEPT: dict[str, list[tuple[str, str, int, int, str]]] = {
    "BM01": [
        ("个体工商户设立登记", "行政许可", 15, 1, "0"),
        ("个体工商户变更登记", "行政许可", 10, 1, "0"),
        ("个体工商户注销登记", "行政许可", 10, 1, "0"),
        ("企业设立登记", "行政许可", 15, 3, "0"),
        ("企业变更登记", "行政许可", 15, 2, "0"),
        ("企业注销登记", "行政许可", 20, 3, "0"),
        ("食品经营许可证核发", "行政许可", 20, 5, "0"),
        ("食品经营许可证变更", "行政许可", 15, 3, "0"),
        ("食品小作坊登记", "行政许可", 15, 5, "0"),
        ("药品零售经营许可", "行政许可", 30, 10, "0"),
        ("医疗器械经营备案", "其他行政权力", 10, 3, "0"),
        ("名称自主申报", "公共服务", 5, 1, "0"),
    ],
    "BM02": [
        ("企业投资项目备案", "其他行政权力", 10, 3, "0"),
        ("企业投资项目核准", "行政许可", 20, 7, "0"),
        ("政府投资项目建议书审批", "行政许可", 20, 7, "0"),
        ("政府投资项目可行性研究报告审批", "行政许可", 20, 10, "0"),
        ("固定资产投资项目节能审查", "行政许可", 20, 7, "0"),
        ("建设工程规划许可证核发", "行政许可", 20, 10, "0"),
        ("建筑工程施工许可证核发", "行政许可", 15, 5, "0"),
        ("商品房预售许可", "行政许可", 20, 7, "0"),
        ("建设项目竣工验收备案", "其他行政权力", 15, 5, "0"),
    ],
    "BM03": [
        ("社会团体成立登记", "行政许可", 30, 10, "0"),
        ("社会团体变更登记", "行政许可", 20, 7, "0"),
        ("民办非企业单位成立登记", "行政许可", 30, 10, "0"),
        ("民办非企业单位变更登记", "行政许可", 20, 7, "0"),
        ("慈善组织认定", "行政确认", 20, 10, "0"),
        ("养老机构备案", "其他行政权力", 10, 5, "0"),
        ("劳务派遣经营许可", "行政许可", 20, 10, "0"),
        ("人力资源服务许可", "行政许可", 20, 10, "0"),
        ("民办职业培训学校办学许可", "行政许可", 30, 15, "0"),
    ],
    "BM04": [
        ("建设用地规划许可证核发", "行政许可", 20, 10, "0"),
        ("临时建设工程规划许可", "行政许可", 20, 7, "0"),
        ("乡村建设规划许可证核发", "行政许可", 20, 10, "0"),
        ("建设工程设计方案审查", "其他行政权力", 15, 7, "0"),
        ("城市建筑垃圾处置核准", "行政许可", 10, 3, "0"),
        ("户外广告设置许可", "行政许可", 15, 5, "100.00"),
        ("临时占用城市绿地审批", "行政许可", 10, 3, "30.00"),
        ("市政设施建设类审批", "行政许可", 15, 5, "0"),
    ],
    "BM05": [
        ("道路普通货物运输经营许可", "行政许可", 20, 7, "10.00"),
        ("出租汽车经营许可", "行政许可", 20, 10, "0"),
        ("机动车维修经营备案", "其他行政权力", 10, 3, "0"),
        ("城市道路占用挖掘许可", "行政许可", 15, 5, "60.00"),
        ("渣土运输处置核准", "行政许可", 10, 3, "0"),
        ("停车场备案", "公共服务", 10, 3, "0"),
        ("临时占道经营许可", "行政许可", 10, 3, "20.00"),
    ],
    "BM06": [
        ("林木采伐许可证核发", "行政许可", 20, 7, "20.00"),
        ("野生动物人工繁育许可", "行政许可", 30, 15, "0"),
        ("取水许可", "行政许可", 30, 15, "50.00"),
        ("河道管理范围内建设项目审批", "行政许可", 20, 10, "0"),
        ("水土保持方案审批", "行政许可", 20, 10, "0"),
        ("农药经营许可", "行政许可", 20, 10, "0"),
        ("农作物种子生产经营许可", "行政许可", 20, 10, "0"),
    ],
    "BM07": [
        ("医疗机构执业登记", "行政许可", 30, 15, "0"),
        ("公共场所卫生许可", "行政许可", 20, 7, "0"),
        ("饮用水供水单位卫生许可", "行政许可", 20, 10, "0"),
        ("举办营业性演出审批", "行政许可", 20, 7, "0"),
        ("娱乐场所经营许可", "行政许可", 20, 10, "0"),
        ("出版物零售经营许可", "行政许可", 20, 10, "0"),
        ("民办幼儿园办学许可", "行政许可", 30, 15, "0"),
        ("高危险性体育项目经营许可", "行政许可", 20, 10, "0"),
    ],
    "BM08": [
        ("政府采购项目进场交易登记", "公共服务", 5, 1, "0"),
        ("工程建设招标投标进场登记", "公共服务", 5, 1, "0"),
        ("国有产权交易进场登记", "公共服务", 5, 1, "0"),
        ("土地出让进场交易登记", "公共服务", 5, 2, "0"),
        ("交易保证金退还登记", "公共服务", 5, 1, "0"),
    ],
    "BM09": [
        ("危险化学品经营许可", "行政许可", 30, 15, "0"),
        ("烟花爆竹经营许可", "行政许可", 20, 10, "0"),
        ("生产经营单位应急预案备案", "其他行政权力", 10, 3, "0"),
    ],
    "BM10": [
        ("临时救助对象认定", "行政确认", 15, 7, "0"),
        ("特困人员救助供养认定", "行政确认", 15, 7, "0"),
        ("最低生活保障对象认定", "行政确认", 20, 10, "0"),
        ("高龄老年人津贴确认", "公共服务", 10, 5, "0"),
    ],
}

# 少数高频事项（在基础权重 1.0 之上额外加权）
HOT_ITEM_BONUS = {
    "个体工商户设立登记": 9.0,
    "食品经营许可证核发": 7.0,
    "企业设立登记": 7.0,
    "公共场所卫生许可": 5.0,
    "高龄老年人津贴确认": 5.0,
    "最低生活保障对象认定": 4.0,
    "企业变更登记": 3.0,
    "个体工商户变更登记": 3.0,
    "机动车维修经营备案": 2.0,
    "政府采购项目进场交易登记": 3.0,
}

CHANNELS = ["窗口", "网上大厅", "APP", "自助终端"]
APPLICANT_TYPES = ["自然人", "法人"]
CASE_STATUSES = ["已办结", "办理中", "已退回", "已撤销"]
EVAL_CHANNELS = ["短信", "APP", "窗口评价器", "网上大厅"]
COMMENT_TAGS = ["非常满意", "满意", "基本满意", "不满意"]
STEP_NAMES = ["受理", "审核", "审批", "办结", "发证"]
ITEM_TYPES = ["行政许可", "公共服务", "行政确认", "其他行政权力"]
REGION_TYPES = ["市辖区", "县"]

# 季节因子（自然月 1..12）
SEASONAL = {
    1: 0.88, 2: 0.80, 3: 1.03, 4: 1.00, 5: 1.04, 6: 1.06,
    7: 1.03, 8: 1.01, 9: 1.04, 10: 1.02, 11: 0.98, 12: 1.03,
}
DOW_FACTORS = [1.12, 1.15, 1.14, 1.13, 1.10, 0.78, 0.62]  # Monday=0 .. Sunday=6
HOURS = [8, 9, 10, 11, 12, 13, 14, 15, 16, 17]
HOUR_WEIGHTS = [6, 12, 15, 14, 4, 8, 15, 14, 9, 3]

BASE_CASES = 79_990          # 基础办件数（另加 12 条重复行 = 80,002 行）
TARGET_EVALS = 30_000        # 正常评价数（另加 18 条孤儿行 = 30,018 行）
EVAL_STALE_DAYS = 45         # case_evals 停更天数（as-of 前 45 天）
EVAL_RESPONSE_BY_CHANNEL = {"窗口": 0.32, "网上大厅": 0.55, "APP": 0.60, "自助终端": 0.40}
EVAL_CHANNEL_MAP = {
    "窗口": (["窗口评价器", "短信", "APP"], [0.45, 0.45, 0.10]),
    "网上大厅": (["网上大厅", "短信", "APP"], [0.50, 0.30, 0.20]),
    "APP": (["APP", "短信"], [0.70, 0.30]),
    "自助终端": (["短信", "窗口评价器", "网上大厅"], [0.50, 0.30, 0.20]),
}
SCORE_WEIGHTS = [(1, 0.03), (2, 0.04), (3, 0.09), (4, 0.22), (5, 0.62)]
SCORE_TO_TAG = {5: "非常满意", 4: "满意", 3: "基本满意", 2: "不满意", 1: "不满意"}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def add_months(d: date, n: int) -> date:
    """返回 d 所在自然月偏移 n 个月后的当月 1 日。"""
    y = d.year + (d.month - 1 + n) // 12
    m = (d.month - 1 + n) % 12 + 1
    return date(y, m, 1)


def days_in_month(y: int, m: int) -> int:
    nxt = add_months(date(y, m, 1), 1)
    return (nxt - date(y, m, 1)).days


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def allocate(total: int, weights: list[float]) -> list[int]:
    """按权重把整数 total 精确分配到各桶（最大余数法，确定性）。"""
    if not weights:
        return []
    s = sum(weights)
    if s <= 0:
        return [0] * len(weights)
    raw = [total * w / s for w in weights]
    floors = [int(math.floor(x)) for x in raw]
    rem = total - sum(floors)
    order = sorted(range(len(weights)), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:rem]:
        floors[i] += 1
    return floors


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt is not None else None


def json_default(obj: Any):
    """JSON 序列化兜底：日期/时间/Decimal 转字符串或浮点数。"""
    if isinstance(obj, (datetime, date)):
        return obj.isoformat(timespec="seconds") if isinstance(obj, datetime) else obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(f"Type {type(obj).__name__} not serializable")


# ---------------------------------------------------------------------------
# 维度与事项定义
# ---------------------------------------------------------------------------

def build_dimensions(rng) -> tuple[list[dict], list[dict], list[dict]]:
    regions = [
        {"region_code": c, "region_name": n, "city_name": CITY_NAME, "region_type": t}
        for c, n, t, _w in REGIONS
    ]
    departments = [
        {"dept_code": c, "dept_name": n, "dept_group": g}
        for c, n, g, _w, _o, _lp in DEPARTMENTS
    ]
    items: list[dict] = []
    seq = 0
    for dept_code, _n, _g, _w, _o, _lp in DEPARTMENTS:
        for name, itype, legal, promise, fee in ITEMS_BY_DEPT[dept_code]:
            seq += 1
            assert promise >= 1 and legal >= promise and legal <= 60, (name, legal, promise)
            items.append({
                "item_code": f"SX{seq:04d}",
                "item_name": name,
                "item_type": itype,
                "dept_code": dept_code,
                "legal_days": legal,
                "promised_days": promise,
                "fee_standard": Decimal(fee),
            })
    assert 60 <= len(items) <= 80, len(items)
    return regions, departments, items


# ---------------------------------------------------------------------------
# 时间轴与月度/日度办件量分配
# ---------------------------------------------------------------------------

def build_calendar(as_of: date, rng) -> tuple[list[tuple[date, int]], str, str, datetime]:
    """计算时间轴并分配每日办件量。

    时间范围：as-of 所在月往前推 24 个完整自然月 + 当月 1 日至 as-of 前一天。
    返回 (每日 (日期, 办件数) 列表, 故障月份 YYYY-MM, 数据起始日, 数据截止时刻)。
    """
    cur_month = date(as_of.year, as_of.month, 1)
    start_month = add_months(cur_month, -24)
    cutoff_ts = datetime.combine(as_of - timedelta(days=1), time(23, 59, 59))
    months: list[date] = []
    m = start_month
    while m <= cur_month:
        months.append(m)
        m = add_months(m, 1)
    assert len(months) == 25

    month_days: dict[str, list[date]] = {}
    month_weights: list[float] = []
    for idx, m in enumerate(months):
        y, mo = m.year, m.month
        if idx == len(months) - 1:
            # 当月：1 日 .. as-of 前一天
            last_day = as_of.day - 1
            days = [date(y, mo, d) for d in range(1, last_day + 1)] if last_day >= 1 else []
        else:
            days = [date(y, mo, d) for d in range(1, days_in_month(y, mo) + 1)]
        month_days[month_key(m)] = days
        month_weights.append(len(days) * SEASONAL[mo] * (1.0 + 0.005 * idx))

    month_keys = [month_key(m) for m in months]
    counts = allocate(BASE_CASES, month_weights)

    # 故障月份 = as-of 前第 3 个自然月（例如 as_of=2026-12-30 -> 2026-09）
    fault_month = month_key(add_months(cur_month, -3))
    fm_idx = month_keys.index(fault_month)
    assert fm_idx >= 3, "故障月份之前需有至少 3 个完整月"
    baseline_prev = sum(counts[fm_idx - 3:fm_idx]) / 3.0
    counts[fm_idx] = round(0.45 * baseline_prev)
    # 其余月份按权重重新分配剩余件数，使总量仍为 BASE_CASES
    others_idx = [i for i in range(len(months)) if i != fm_idx]
    others_alloc = allocate(BASE_CASES - counts[fm_idx], [month_weights[i] for i in others_idx])
    for j, i in enumerate(others_idx):
        counts[i] = others_alloc[j]

    # 月 -> 日分配（星期因子 + 随机抖动），按最大余数法精确落到日
    day_counts: list[tuple[date, int]] = []
    for i, mk in enumerate(month_keys):
        days = month_days[mk]
        if not days or counts[i] == 0:
            continue
        w = [DOW_FACTORS[d.weekday()] * rng.uniform(0.90, 1.10) for d in days]
        alloc = allocate(counts[i], w)
        for d, n in zip(days, alloc):
            if n > 0:
                day_counts.append((d, n))

    return day_counts, fault_month, start_month.isoformat(), cutoff_ts


def generate_base_cases(as_of: date, rng, regions, items) -> tuple[list[dict], str, str, datetime]:
    """生成基础办件（80k 左右，故障注入前）。返回 (cases, fault_month, data_start, cutoff_ts)。"""
    cur_month = date(as_of.year, as_of.month, 1)
    start_month = add_months(cur_month, -24)
    data_start = start_month
    cutoff_ts = datetime.combine(as_of - timedelta(days=1), time(23, 59, 59))

    day_counts, fault_month, _data_start_iso, _cutoff = build_calendar(as_of, rng)
    month_keys = [month_key(add_months(start_month, k)) for k in range(25)]

    # 查表结构
    region_codes = [r["region_code"] for r in regions]
    region_weights = [w for _c, _n, _t, w in REGIONS]
    item_codes = [it["item_code"] for it in items]
    item_by_code = {it["item_code"]: it for it in items}
    item_weights = [1.0 + HOT_ITEM_BONUS.get(it["item_name"], 0.0) for it in items]
    dept_params = {c: (o, lp) for c, _n, _g, _w, o, lp in DEPARTMENTS}

    # 按月份计算渠道权重（线上渠道占比随时间缓慢上升）
    def channel_weights_for(mi: int) -> list[float]:
        t = min(max(mi, 0), 24) / 24.0
        window = 0.50 - 0.14 * t
        online = 0.28 + 0.09 * t
        app = 0.14 + 0.05 * t
        self_kiosk = 0.08
        return [window, online, app, self_kiosk]

    cases: list[dict] = []
    month_seq: Counter[str] = Counter()

    for day, n in day_counts:
        mk = month_key(day)
        mi = month_keys.index(mk)
        # 受理时刻（当天 8:00-17:59，按小时峰谷权重）
        hours = rng.choices(HOURS, weights=HOUR_WEIGHTS, k=n)
        minutes = rng.choices(range(60), k=n)
        seconds = rng.choices(range(60), k=n)
        accepts = sorted(
            datetime.combine(day, time(h, mi_, se)) for h, mi_, se in zip(hours, minutes, seconds)
        )
        items_d = rng.choices(item_codes, weights=item_weights, k=n)
        regions_d = rng.choices(region_codes, weights=region_weights, k=n)
        channels_d = rng.choices(CHANNELS, weights=channel_weights_for(mi), k=n)
        u_status = rng.choices(range(1000), k=n)
        u_overdue = rng.choices(range(10000), k=n)
        u_applicant = rng.choices(range(10000), k=n)

        for i in range(n):
            accept_time = accepts[i]
            item = item_by_code[items_d[i]]
            dept_code = item["dept_code"]
            overdue_rate, legal_prob = dept_params[dept_code]
            promise = item["promised_days"]
            # 状态：已办结 88%, 办理中 7%, 已退回 3%, 已撤销 2%
            u = u_status[i]
            if u < 880:
                status = "已办结"
            elif u < 950:
                status = "办理中"
            elif u < 980:
                status = "已退回"
            else:
                status = "已撤销"

            finish_time = None
            actual_days = None
            is_overdue = None
            if status == "已办结":
                if u_overdue[i] < int(overdue_rate * 10000):
                    extra_max = min(10, 2 * promise)
                    actual = promise + rng.randint(1, max(1, extra_max))
                    actual = min(actual, 3 * promise)
                    if actual <= promise:
                        actual = min(promise + 1, 3 * promise)
                else:
                    actual = rng.randint(1, promise)
                finish_time = accept_time + timedelta(days=actual)
                if finish_time > cutoff_ts:
                    status = "办理中"
                    finish_time = None
                else:
                    actual_days = actual
                    is_overdue = "是" if actual > promise else "否"

            applicant = "法人" if (u_applicant[i] / 10000.0) < legal_prob else "自然人"
            month_seq[mk] += 1
            case_id = f"BJ{mk.replace('-', '')}{month_seq[mk]:06d}"
            cases.append({
                "case_id": case_id,
                "item_code": item["item_code"],
                "dept_code": dept_code,
                "region_code": regions_d[i],
                "apply_channel": channels_d[i],
                "applicant_type": applicant,
                "accept_time": accept_time,
                "finish_time": finish_time,
                "case_status": status,
                "actual_days": actual_days,
                "promise_days": promise,
                "is_overdue": is_overdue,
                "fee_amount": item["fee_standard"],
                "handler_id": f"GW{rng.randint(1, 120):04d}",
            })

    return cases, fault_month, data_start.isoformat(), cutoff_ts


# ---------------------------------------------------------------------------
# 办理环节 / 评价基础数据
# ---------------------------------------------------------------------------

def generate_steps(base_cases: list[dict], cutoff_ts: datetime, rng) -> tuple[list[dict], dict[str, list[dict]], int]:
    steps: list[dict] = []
    by_case: dict[str, list[dict]] = defaultdict(list)
    seq = 0

    def add_step(case_id: str, step_no: int, name: str, st: datetime, en: datetime):
        nonlocal seq
        seq += 1
        row = {
            "step_id": f"BZ{seq:07d}",
            "case_id": case_id,
            "step_no": step_no,
            "step_name": name,
            "step_start_time": st,
            "step_end_time": en,
            "operator_id": f"GW{rng.randint(1, 120):04d}",
        }
        steps.append(row)
        by_case[case_id].append(row)
        return row

    for c in base_cases:
        case_id = c["case_id"]
        t0: datetime = c["accept_time"]
        completed = c["case_status"] == "已办结"
        finish = c["finish_time"] if completed else None
        boundary = finish if completed else cutoff_ts
        step_no = 0

        # 受理
        end1 = min(t0 + timedelta(minutes=rng.randint(5, 120)), boundary)
        if end1 < t0:
            end1 = t0
        step_no += 1
        add_step(case_id, step_no, "受理", t0, end1)
        prev_end = end1

        # 审核（8%）+ 审批（审核中的 25%）
        if rng.random() < 0.08:
            start = min(prev_end + timedelta(minutes=rng.randint(0, 30)), boundary)
            end = min(start + timedelta(minutes=rng.randint(10, 240)), boundary)
            if end < start:
                end = start
            step_no += 1
            add_step(case_id, step_no, "审核", start, end)
            prev_end = end
            if rng.random() < 0.25:
                start = min(prev_end + timedelta(minutes=rng.randint(0, 30)), boundary)
                end = min(start + timedelta(minutes=rng.randint(10, 180)), boundary)
                if end < start:
                    end = start
                step_no += 1
                add_step(case_id, step_no, "审批", start, end)
                prev_end = end

        if completed and finish is not None:
            # 办结
            start = max(prev_end, finish - timedelta(minutes=rng.randint(10, 120)))
            if start > finish:
                start = finish
            step_no += 1
            add_step(case_id, step_no, "办结", start, finish)
            # 发证（已办结的 5%）
            if rng.random() < 0.05:
                s = finish
                e = min(finish + timedelta(minutes=rng.randint(5, 60)), cutoff_ts)
                if e < s:
                    e = s
                step_no += 1
                add_step(case_id, step_no, "发证", s, e)

    return steps, by_case, seq


def generate_evals(base_cases: list[dict], eval_cutoff_ts: datetime, rng) -> list[dict]:
    """为办结时间早于停更截止点的已办结办件按渠道响应率加权抽样生成评价。"""
    eligible = [
        c for c in base_cases
        if c["case_status"] == "已办结" and c["finish_time"] is not None and c["finish_time"] <= eval_cutoff_ts
    ]
    target = min(TARGET_EVALS, len(eligible))
    # Efraimidis-Spirakis 加权无放回抽样（确定性）
    keyed: list[tuple[float, int]] = []
    for idx, c in enumerate(eligible):
        w = EVAL_RESPONSE_BY_CHANNEL.get(c["apply_channel"], 0.40)
        u = rng.random()
        key = (u ** (1.0 / w)) if u > 0 else 0.0
        keyed.append((key, idx))
    keyed.sort(key=lambda x: (-x[0], x[1]))
    chosen = sorted(idx for _k, idx in keyed[:target])

    score_values = [s for s, _w in SCORE_WEIGHTS]
    score_w = [w for _s, w in SCORE_WEIGHTS]
    lag_values = [0, 1, 2, 3, 5, 7, 10]
    lag_w = [0.30, 0.20, 0.15, 0.12, 0.10, 0.08, 0.05]

    evals: list[dict] = []
    for seq, idx in enumerate(chosen, start=1):
        c = eligible[idx]
        finish: datetime = c["finish_time"]
        # 评价渠道与申请渠道相关
        ch_names, ch_w = EVAL_CHANNEL_MAP[c["apply_channel"]]
        eval_channel = rng.choices(ch_names, weights=ch_w, k=1)[0]
        lag_days = rng.choices(lag_values, weights=lag_w, k=1)[0]
        eval_time = finish + timedelta(days=lag_days, seconds=rng.randint(0, 86_399))
        if eval_time > eval_cutoff_ts:
            # 不越过停更截止点，留出随机提前量避免全部堆在同一秒
            eval_time = eval_cutoff_ts - timedelta(seconds=rng.randint(60, 7_200))
            if eval_time < finish:
                eval_time = finish
        score = rng.choices(score_values, weights=score_w, k=1)[0]
        evals.append({
            "eval_id": f"EV{seq:06d}",
            "case_id": c["case_id"],
            "eval_time": eval_time,
            "satisfaction_score": score,
            "eval_channel": eval_channel,
            "comment_tag": SCORE_TO_TAG[score],
        })

    # 保证最新评价时间恰好停在 as_of 前 45 天（停更故障 F14）
    if evals:
        max_row = max(evals, key=lambda r: r["eval_time"])
        if max_row["eval_time"] < eval_cutoff_ts:
            max_row["eval_time"] = eval_cutoff_ts
        # 确保没有任何行越过截止点
        for r in evals:
            if r["eval_time"] > eval_cutoff_ts:
                r["eval_time"] = eval_cutoff_ts
    return evals


# ---------------------------------------------------------------------------
# 默认体检规则（25 条）与规则求值（自检用，语义与 docs/CONTRACT.md 一致）
# ---------------------------------------------------------------------------

def build_default_rules() -> list[dict]:
    R = []

    def add(rule_id, name, table, column, rule_type, threshold, params, severity, description):
        R.append({
            "id": rule_id,
            "name": name,
            "table": table,
            "column": column,
            "rule_type": rule_type,
            "threshold": threshold,
            "params": params,
            "severity": severity,
            "enabled": True,
            "is_default": True,
            "description": description,
        })

    # 1. 空值率（threshold = 允许的最大空值率，默认 0.05）
    add("hr_null_cases_region_code", "cases.region_code 空值率", "cases", "region_code", "null_rate", 0.05,
        {}, "high", "办件归属区县为空的比例不应超过 5%（空值率 = NULL 行数 / 总行数）")
    add("hr_null_case_steps_operator_id", "case_steps.operator_id 空值率", "case_steps", "operator_id", "null_rate", 0.05,
        {}, "medium", "办理环节经办人工号为空的比例不应超过 5%")
    add("hr_null_case_evals_comment_tag", "case_evals.comment_tag 空值率", "case_evals", "comment_tag", "null_rate", 0.05,
        {}, "low", "评价标签为空的比例不应超过 5%")
    add("hr_null_cases_dept_code", "cases.dept_code 空值率", "cases", "dept_code", "null_rate", 0.05,
        {}, "high", "办件所属部门为空的比例不应超过 5%（正常数据应为 0）")

    # 2. 唯一性（threshold = 允许的重复多余行数，默认 0）
    add("hr_uniq_cases_case_id", "cases.case_id 唯一性", "cases", "case_id", "uniqueness", 0,
        {"key_columns": ["case_id"]}, "high", "办件编号 case_id 应唯一，重复多余行数不得超过 0")
    add("hr_uniq_case_steps_case_step", "case_steps (case_id, step_no) 组合键唯一性", "case_steps", None, "uniqueness", 0,
        {"key_columns": ["case_id", "step_no"]}, "high", "同一办件的环节序号应唯一，组合键重复多余行数不得超过 0")
    add("hr_uniq_case_evals_eval_id", "case_evals.eval_id 唯一性", "case_evals", "eval_id", "uniqueness", 0,
        {"key_columns": ["eval_id"]}, "high", "评价编号 eval_id 应唯一")
    add("hr_uniq_case_evals_case_id", "case_evals.case_id 唯一性", "case_evals", "case_id", "uniqueness", 0,
        {"key_columns": ["case_id"]}, "medium", "一件办件最多一条评价，case_id 应唯一")

    # 3. 枚举值域（threshold = 允许的未登记值行数，默认 0）
    add("hr_enum_cases_apply_channel", "cases.apply_channel 枚举值域", "cases", "apply_channel", "enum_domain", 0,
        {"allowed_values": CHANNELS}, "high", "申请渠道仅允许登记值域：窗口/网上大厅/APP/自助终端")
    add("hr_enum_cases_case_status", "cases.case_status 枚举值域", "cases", "case_status", "enum_domain", 0,
        {"allowed_values": CASE_STATUSES}, "high", "办件状态仅允许登记值域：已办结/办理中/已退回/已撤销")
    add("hr_enum_case_evals_comment_tag", "case_evals.comment_tag 枚举值域", "case_evals", "comment_tag", "enum_domain", 0,
        {"allowed_values": COMMENT_TAGS}, "medium", "评价标签仅允许登记值域：非常满意/满意/基本满意/不满意")
    add("hr_enum_cases_applicant_type", "cases.applicant_type 枚举值域", "cases", "applicant_type", "enum_domain", 0,
        {"allowed_values": APPLICANT_TYPES}, "medium", "申请人类型仅允许：自然人/法人")
    add("hr_enum_case_evals_eval_channel", "case_evals.eval_channel 枚举值域", "case_evals", "eval_channel", "enum_domain", 0,
        {"allowed_values": EVAL_CHANNELS}, "low", "评价渠道仅允许：短信/APP/窗口评价器/网上大厅")

    # 4. 数值范围/异常（threshold = 允许的违规行数，默认 0）
    add("hr_range_cases_fee_amount_min", "cases.fee_amount 非负", "cases", "fee_amount", "value_range", 0,
        {"min": 0}, "high", "收费金额不得为负数")
    add("hr_range_cases_actual_days", "cases.actual_days 范围", "cases", "actual_days", "value_range", 0,
        {"min": 0, "max_ratio_column": "promise_days", "max_ratio": 3}, "high",
        "实际办结天数不得为负，且不得超过承诺时限的 3 倍")
    add("hr_range_case_evals_score", "case_evals.satisfaction_score 范围", "case_evals", "satisfaction_score", "value_range", 0,
        {"min": 1, "max": 5}, "medium", "满意度评分必须为 1~5 的整数")
    add("hr_range_cases_promise_days", "cases.promise_days 范围", "cases", "promise_days", "value_range", 0,
        {"min": 1, "max": 60}, "high", "承诺办结天数必须在 1~60 天之间")
    add("hr_range_cases_time_order", "cases.finish_time 不早于 accept_time", "cases", "finish_time", "value_range", 0,
        {"gte_column": "accept_time"}, "high", "办结时间不得早于受理时间（时间逻辑异常）")

    # 5. 时间新鲜度（threshold = 允许的最大停滞天数，默认 7）
    add("hr_fresh_case_evals_eval_time", "case_evals.eval_time 新鲜度", "case_evals", "eval_time", "freshness", 7,
        {}, "high", "评价表最新评价时间距运行当天不得超过 7 天（停更检测）")
    add("hr_fresh_cases_accept_time", "cases.accept_time 新鲜度", "cases", "accept_time", "freshness", 7,
        {}, "high", "办件表最新受理时间距运行当天不得超过 7 天")
    add("hr_fresh_case_steps_step_start_time", "case_steps.step_start_time 新鲜度", "case_steps", "step_start_time", "freshness", 7,
        {}, "medium", "环节表最新开始时间距运行当天不得超过 7 天")

    # 6. 行数波动（threshold = 允许的最大相对偏差，默认 0.40；基线 = 前 3 个完整月均值）
    add("hr_volume_cases_accept_time", "cases.accept_time 月度行数波动", "cases", "accept_time", "row_volume", 0.40,
        {"baseline_months": 3}, "high", "按月统计受理行数，较前 3 个完整月均值的相对偏差不得超过 40%")

    # 7. 跨表一致性（threshold = 允许的违规行数/差值，默认 0）
    add("hr_cross_case_steps_orphan", "case_steps.case_id 外键孤儿行", "case_steps", "case_id", "cross_table_consistency", 0,
        {"mode": "orphan", "parent_table": "cases", "parent_column": "case_id"}, "high",
        "办理环节的 case_id 必须存在于 cases 表")
    add("hr_cross_case_evals_orphan", "case_evals.case_id 外键孤儿行", "case_evals", "case_id", "cross_table_consistency", 0,
        {"mode": "orphan", "parent_table": "cases", "parent_column": "case_id"}, "medium",
        "评价记录的 case_id 必须存在于 cases 表")
    add("hr_cross_cases_steps_completed", "cases 与 case_steps 月度已办结件数汇总一致", "cases", "case_status", "cross_table_consistency", 0,
        {
            "mode": "summary",
            "child_table": "case_steps",
            "parent_filter": "case_status = '已办结'",
            "child_filter": "step_name = '办结'",
            "join_key": "case_id",
            "time_column": "accept_time",
            "granularity": "month",
        }, "high",
        "按受理月份统计：cases 中已办结件数应等于 case_steps 中出现「办结」环节的办件数")
    return R


def _sql_quote_str(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def eval_rule(con, rule: dict, reference_date: date) -> dict:
    """按 CONTRACT 语义在 DuckDB 中执行一条体检规则，返回 {triggered, issue_count, evidence}。"""
    rt = rule["rule_type"]
    table = rule["table"]
    column = rule.get("column")
    thr = rule["threshold"]
    params = rule.get("params") or {}
    ev: dict[str, Any] = {}

    def rows_to_dicts(cur) -> list[dict]:
        cols = [d[0] for d in cur.description]
        out = []
        for r in cur.fetchall():
            d = {}
            for k, v in zip(cols, r):
                if isinstance(v, Decimal):
                    d[k] = float(v)
                elif isinstance(v, datetime):
                    d[k] = iso(v)
                elif isinstance(v, date):
                    d[k] = v.isoformat()
                else:
                    d[k] = v
            out.append(d)
        return out

    if rt == "null_rate":
        total, nulls = con.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {column} IS NULL) FROM {table}"
        ).fetchone()
        rate = (nulls / total) if total else 0.0
        ev = {
            "total_rows": total,
            "null_rows": nulls,
            "null_rate": round(rate, 6),
            "threshold": thr,
            "sample_rows": rows_to_dicts(con.execute(
                f"SELECT * FROM {table} WHERE {column} IS NULL LIMIT 5")),
        }
        trig = rate > thr

    elif rt == "uniqueness":
        key_cols = params.get("key_columns") or [column]
        keys_sql = ", ".join(key_cols)
        groups = con.execute(
            f"SELECT {keys_sql}, COUNT(*) AS c FROM {table} GROUP BY {keys_sql} HAVING COUNT(*) > 1 ORDER BY c DESC, {keys_sql}"
        ).fetchall()
        dup_groups = len(groups)
        dup_extra = sum(int(g[-1]) - 1 for g in groups)
        sample_keys = [list(g[:-1]) for g in groups[:10]]
        ev = {
            "key_columns": key_cols,
            "duplicate_key_groups": dup_groups,
            "duplicate_extra_rows": dup_extra,
            "threshold": thr,
            "sample_keys": sample_keys,
        }
        trig = dup_extra > thr

    elif rt == "enum_domain":
        allowed = params.get("allowed_values") or []
        in_sql = ", ".join(_sql_quote_str(v) for v in allowed)
        total = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        bad = con.execute(
            f"SELECT {column} AS value, COUNT(*) AS c FROM {table} "
            f"WHERE {column} IS NOT NULL AND {column} NOT IN ({in_sql}) GROUP BY 1 ORDER BY c DESC, 1"
        ).fetchall()
        invalid_rows = sum(int(r[1]) for r in bad)
        ev = {
            "allowed_values": allowed,
            "total_rows": total,
            "invalid_rows": invalid_rows,
            "invalid_rate": round(invalid_rows / total, 6) if total else 0.0,
            "threshold": thr,
            "invalid_values": [{"value": r[0], "count": int(r[1])} for r in bad],
            "sample_rows": rows_to_dicts(con.execute(
                f"SELECT * FROM {table} WHERE {column} IS NOT NULL AND {column} NOT IN ({in_sql}) ORDER BY {column} LIMIT 5")),
        }
        trig = invalid_rows > thr

    elif rt == "value_range":
        conds: list[str] = []
        if "min" in params and params["min"] is not None:
            conds.append(f"{column} < {params['min']}")
        if "max" in params and params["max"] is not None:
            conds.append(f"{column} > {params['max']}")
        if params.get("gte_column"):
            gc = params["gte_column"]
            conds.append(f"({column} IS NOT NULL AND {gc} IS NOT NULL AND {column} < {gc})")
        if params.get("lte_column"):
            lc = params["lte_column"]
            conds.append(f"({column} IS NOT NULL AND {lc} IS NOT NULL AND {column} > {lc})")
        if params.get("max_ratio_column"):
            rc = params["max_ratio_column"]
            ratio = params.get("max_ratio", 1)
            conds.append(f"({column} IS NOT NULL AND {rc} IS NOT NULL AND {column} > {ratio} * {rc})")
        where = " OR ".join(f"({c})" for c in conds) if conds else "FALSE"
        total = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        violating = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
        mn, mx = con.execute(f"SELECT MIN({column}), MAX({column}) FROM {table} WHERE {column} IS NOT NULL").fetchone()
        ev = {
            "conditions": params,
            "total_rows": total,
            "violating_rows": violating,
            "violating_rate": round(violating / total, 6) if total else 0.0,
            "threshold": thr,
            "column_min": float(mn) if isinstance(mn, Decimal) else mn,
            "column_max": float(mx) if isinstance(mx, Decimal) else mx,
            "sample_rows": rows_to_dicts(con.execute(
                f"SELECT * FROM {table} WHERE {where} ORDER BY 1 LIMIT 5")),
        }
        trig = violating > thr

    elif rt == "freshness":
        max_time = con.execute(f"SELECT MAX({column}) FROM {table}").fetchone()[0]
        if max_time is None:
            stale_days = 10 ** 6
            max_iso = None
        else:
            if isinstance(max_time, datetime):
                max_d = max_time.date()
            else:
                max_d = max_time
            stale_days = (reference_date - max_d).days
            max_iso = max_time.isoformat(timespec="seconds") if isinstance(max_time, datetime) else str(max_time)
        ev = {
            "column": f"{table}.{column}",
            "max_time": max_iso,
            "reference_date": reference_date.isoformat(),
            "stale_days": stale_days,
            "threshold_days": thr,
        }
        trig = stale_days > thr

    elif rt == "row_volume":
        base_months = int(params.get("baseline_months", 3))
        rows = con.execute(
            f"SELECT strftime({column}, '%Y-%m') AS m, COUNT(*) AS c FROM {table} "
            f"WHERE {column} IS NOT NULL GROUP BY 1 ORDER BY 1"
        ).fetchall()
        latest_month = rows[-1][0] if rows else None
        month_entries = []
        anomalies = []
        for i, (m, cnt) in enumerate(rows):
            entry: dict[str, Any] = {"month": m, "count": int(cnt), "baseline": None, "deviation": None,
                                     "anomaly": False, "excluded": m == latest_month}
            if m == latest_month or i == 0:
                month_entries.append(entry)
                continue
            prev = [int(rows[j][1]) for j in range(max(0, i - base_months), i)]
            baseline = sum(prev) / len(prev)
            dev = (cnt - baseline) / baseline if baseline else 0.0
            entry["baseline"] = round(baseline, 2)
            entry["deviation"] = round(dev, 6)
            entry["anomaly"] = abs(dev) > thr
            if entry["anomaly"]:
                anomalies.append({k: entry[k] for k in ("month", "count", "baseline", "deviation")})
            month_entries.append(entry)
        ev = {
            "time_column": f"{table}.{column}",
            "granularity": "month",
            "baseline_months": base_months,
            "threshold": thr,
            "latest_month_excluded": latest_month,
            "months": month_entries,
            "anomalies": anomalies,
        }
        trig = len(anomalies) > 0

    elif rt == "cross_table_consistency":
        mode = params.get("mode", "orphan")
        if mode == "orphan":
            parent_table = params["parent_table"]
            parent_col = params["parent_column"]
            total = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            orphan_rows = con.execute(
                f"SELECT COUNT(*) FROM {table} t WHERE t.{column} IS NOT NULL AND NOT EXISTS "
                f"(SELECT 1 FROM {parent_table} p WHERE p.{parent_col} = t.{column})"
            ).fetchone()[0]
            samples = con.execute(
                f"SELECT DISTINCT t.{column} FROM {table} t WHERE t.{column} IS NOT NULL AND NOT EXISTS "
                f"(SELECT 1 FROM {parent_table} p WHERE p.{parent_col} = t.{column}) ORDER BY 1 LIMIT 10"
            ).fetchall()
            ev = {
                "mode": "orphan",
                "child_table": table,
                "child_column": column,
                "parent_table": parent_table,
                "parent_column": parent_col,
                "total_rows": total,
                "orphan_rows": orphan_rows,
                "orphan_rate": round(orphan_rows / total, 6) if total else 0.0,
                "threshold": thr,
                "sample_values": [r[0] for r in samples],
            }
            trig = orphan_rows > thr
        else:  # summary
            child_table = params["child_table"]
            parent_filter = params.get("parent_filter") or "TRUE"
            child_filter = params.get("child_filter") or "TRUE"
            join_key = params.get("join_key", "case_id")
            time_col = params.get("time_column", "accept_time")
            left_rows = con.execute(
                f"SELECT strftime({time_col}, '%Y-%m') AS m, COUNT(DISTINCT {join_key}) AS c FROM {table} "
                f"WHERE ({parent_filter}) AND {time_col} IS NOT NULL GROUP BY 1 ORDER BY 1"
            ).fetchall()
            right_rows = con.execute(
                f"SELECT strftime(p.{time_col}, '%Y-%m') AS m, COUNT(DISTINCT p.{join_key}) AS c FROM {table} p "
                f"JOIN {child_table} c ON c.{join_key} = p.{join_key} "
                f"WHERE ({child_filter}) AND p.{time_col} IS NOT NULL GROUP BY 1 ORDER BY 1"
            ).fetchall()
            left_map = {m: int(c) for m, c in left_rows}
            right_map = {m: int(c) for m, c in right_rows}
            all_months = sorted(set(left_map) | set(right_map))
            mismatched = []
            total_abs = 0
            for m in all_months:
                lc = left_map.get(m, 0)
                rc = right_map.get(m, 0)
                diff = lc - rc
                if abs(diff) > thr:
                    total_abs += abs(diff)
                    sample = [r[0] for r in con.execute(
                        f"SELECT DISTINCT p.{join_key} FROM {table} p "
                        f"WHERE strftime(p.{time_col}, '%Y-%m') = ? AND ({parent_filter}) "
                        f"AND NOT EXISTS (SELECT 1 FROM {child_table} c WHERE c.{join_key} = p.{join_key} AND ({child_filter})) "
                        f"ORDER BY 1 LIMIT 10", [m]
                    ).fetchall()]
                    mismatched.append({
                        "period": m, "left_count": lc, "right_count": rc, "diff": diff, "sample_keys": sample,
                    })
            ev = {
                "mode": "summary",
                "parent_table": table,
                "child_table": child_table,
                "parent_filter": parent_filter,
                "child_filter": child_filter,
                "join_key": join_key,
                "time_column": time_col,
                "granularity": "month",
                "threshold": thr,
                "mismatched_periods": mismatched,
                "total_abs_diff": total_abs,
            }
            trig = len(mismatched) > 0
    else:
        raise ValueError(f"unsupported rule_type in generator self-check: {rt}")

    return {"triggered": bool(trig), "issue_count": 1 if trig else 0, "evidence": ev}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def write_duckdb(out_path: Path, regions, departments, items, cases, steps, evals,
                 meta: dict[str, str]) -> None:
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(tmp_path))
    try:
        con.execute("""
            CREATE TABLE dim_region (
                region_code VARCHAR PRIMARY KEY,
                region_name VARCHAR NOT NULL,
                city_name   VARCHAR NOT NULL,
                region_type VARCHAR NOT NULL
            );
        """)
        con.execute("""
            CREATE TABLE dim_department (
                dept_code  VARCHAR PRIMARY KEY,
                dept_name  VARCHAR NOT NULL,
                dept_group VARCHAR NOT NULL
            );
        """)
        con.execute("""
            CREATE TABLE dim_item (
                item_code     VARCHAR PRIMARY KEY,
                item_name     VARCHAR NOT NULL,
                item_type     VARCHAR NOT NULL,
                dept_code     VARCHAR NOT NULL,
                legal_days    INTEGER NOT NULL,
                promised_days INTEGER NOT NULL,
                fee_standard  DECIMAL(10, 2) NOT NULL
            );
        """)
        # 注意：cases.case_id 与 case_steps(case_id, step_no) 在演示库中故意不建主键约束，
        # 以便植入重复键故障（逻辑主键见数据字典）。
        con.execute("""
            CREATE TABLE cases (
                case_id        VARCHAR,
                item_code      VARCHAR,
                dept_code      VARCHAR,
                region_code    VARCHAR,
                apply_channel  VARCHAR,
                applicant_type VARCHAR,
                accept_time    TIMESTAMP,
                finish_time    TIMESTAMP,
                case_status    VARCHAR,
                actual_days    INTEGER,
                promise_days   INTEGER,
                is_overdue     VARCHAR,
                fee_amount     DECIMAL(10, 2),
                handler_id     VARCHAR
            );
        """)
        con.execute("""
            CREATE TABLE case_steps (
                step_id         VARCHAR PRIMARY KEY,
                case_id         VARCHAR,
                step_no         INTEGER,
                step_name       VARCHAR,
                step_start_time TIMESTAMP,
                step_end_time   TIMESTAMP,
                operator_id     VARCHAR
            );
        """)
        con.execute("""
            CREATE TABLE case_evals (
                eval_id            VARCHAR PRIMARY KEY,
                case_id            VARCHAR,
                eval_time          TIMESTAMP,
                satisfaction_score INTEGER,
                eval_channel       VARCHAR,
                comment_tag        VARCHAR
            );
        """)
        con.execute("CREATE TABLE demo_meta (key VARCHAR PRIMARY KEY, value VARCHAR);")

        def append_rows(table: str, columns: list[str], rows: list[dict]) -> None:
            ap = con.appender(table)
            for r in rows:
                ap.append_row(*[r[c] for c in columns])
            ap.flush()
            del ap

        append_rows("dim_region", ["region_code", "region_name", "city_name", "region_type"], regions)
        append_rows("dim_department", ["dept_code", "dept_name", "dept_group"], departments)
        append_rows("dim_item", ["item_code", "item_name", "item_type", "dept_code",
                                 "legal_days", "promised_days", "fee_standard"], items)
        append_rows("cases", ["case_id", "item_code", "dept_code", "region_code", "apply_channel",
                              "applicant_type", "accept_time", "finish_time", "case_status",
                              "actual_days", "promise_days", "is_overdue", "fee_amount", "handler_id"], cases)
        append_rows("case_steps", ["step_id", "case_id", "step_no", "step_name",
                                   "step_start_time", "step_end_time", "operator_id"], steps)
        append_rows("case_evals", ["eval_id", "case_id", "eval_time", "satisfaction_score",
                                   "eval_channel", "comment_tag"], evals)
        ap = con.appender("demo_meta")
        for k, v in meta.items():
            ap.append_row(k, v)
        ap.flush()
        del ap

        if out_path.exists():
            out_path.unlink()
        con.close()
        con = None
        tmp_path.replace(out_path)
    finally:
        if con is not None:
            con.close()
        if tmp_path.exists():
            tmp_path.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成政务政务服务合成演示库（全部为合成数据）")
    parser.add_argument("--as-of", dest="as_of", default=None, help="基准日期 YYYY-MM-DD，默认当天")
    parser.add_argument("--seed", type=int, default=42, help="随机种子，默认 42")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "demo.duckdb"), help="输出 DuckDB 路径")
    parser.add_argument("--csv", action="store_true", help="额外导出各表 CSV 到 data/csv/")
    parser.add_argument("--faults-out", default=str(PROJECT_ROOT / "data" / "demo_faults.json"))
    parser.add_argument("--rules-out", default=str(PROJECT_ROOT / "data" / "seed_health_rules.json"))
    parser.add_argument("--skip-verify", action="store_true", help="跳过生成后的默认规则自检")
    args = parser.parse_args(argv)

    t_start = _time.time()
    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    if as_of.day == 1:
        # 当月至今为空：仍可生成 24 个完整自然月，但故障月份与新鲜度按 as-of 当天语义
        pass
    seed = args.seed
    import random
    rng = random.Random(seed)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = PROJECT_ROOT / out_path

    # ---------- 1. 维表 ----------
    regions, departments, items = build_dimensions(rng)

    # ---------- 2. 基础办件 ----------
    base_cases, fault_month, data_start_iso, cutoff_ts = generate_base_cases(
        as_of, rng, regions, items
    )
    data_start = date.fromisoformat(data_start_iso)
    assert len(base_cases) == BASE_CASES, len(base_cases)
    # 校验时间范围约束
    assert min(c["accept_time"] for c in base_cases).date() >= data_start
    assert max(c["accept_time"] for c in base_cases) <= cutoff_ts
    assert all(c["finish_time"] is None or c["finish_time"] <= cutoff_ts for c in base_cases)

    # ---------- 3. 基础环节 + 基础评价 ----------
    steps, steps_by_case, last_step_seq = generate_steps(base_cases, cutoff_ts, rng)
    eval_cutoff_ts = datetime.combine(as_of - timedelta(days=EVAL_STALE_DAYS), time(16, 0, 0))
    evals = generate_evals(base_cases, eval_cutoff_ts, rng)
    next_step_seq = last_step_seq
    next_eval_seq = len(evals)

    # ---------- 4. 故障注入 ----------
    rng_f = random.Random(seed + 1000)  # 故障注入使用独立随机流，避免扰动基础分布
    used_case_idx: set[int] = set()

    def pick_indices(pool: list[int], k: int) -> list[int]:
        avail = [i for i in pool if i not in used_case_idx]
        assert len(avail) >= k, f"候选不足: need {k}, have {len(avail)}"
        chosen = rng_f.sample(avail, k)
        used_case_idx.update(chosen)
        return chosen

    n_base = len(base_cases)
    completed_pool = [i for i, c in enumerate(base_cases) if c["case_status"] == "已办结"]

    # --- F13 时间逻辑异常：finish_time 早于 accept_time（6 条，归入 value_range）---
    f13_pool = [
        i for i in completed_pool
        if base_cases[i]["accept_time"] >= datetime.combine(data_start + timedelta(days=10), time(0, 0))
    ]
    f13_idx = pick_indices(f13_pool, 6)
    f13_details = []
    for i in f13_idx:
        c = base_cases[i]
        old_finish = c["finish_time"]
        new_finish = c["accept_time"] - timedelta(days=rng_f.randint(1, 5), hours=rng_f.randint(0, 5))
        c["finish_time"] = new_finish
        c["actual_days"] = 0
        c["is_overdue"] = "否"
        for s in steps_by_case[c["case_id"]]:
            if s["step_name"] == "办结":
                s["step_end_time"] = new_finish
                s["step_start_time"] = new_finish - timedelta(minutes=30)
            elif s["step_name"] == "发证":
                s["step_start_time"] = new_finish
                s["step_end_time"] = new_finish + timedelta(minutes=20)
        f13_details.append({"case_id": c["case_id"], "accept_time": iso(c["accept_time"]),
                            "finish_time": iso(new_finish), "old_finish_time": iso(old_finish)})

    # --- F12 promise_days 异常（0/负值，4 条，选在办件「办理中」行）---
    pending_pool = [i for i, c in enumerate(base_cases) if c["case_status"] == "办理中"]
    f12_idx = pick_indices(pending_pool, 4)
    f12_values = [0, 0, -1, -2]
    f12_details = []
    for i, val in zip(f12_idx, f12_values):
        base_cases[i]["promise_days"] = val
        f12_details.append({"case_id": base_cases[i]["case_id"], "promise_days": val})

    # --- F10 actual_days 异常大值（10 条：5 条 999，5 条 >3×promise_days）---
    f10_idx = pick_indices(completed_pool, 10)
    f10_details = []
    for j, i in enumerate(f10_idx):
        c = base_cases[i]
        if j < 5:
            c["actual_days"] = 999
        else:
            c["actual_days"] = c["promise_days"] * 4 + 1
        c["is_overdue"] = "是"
        f10_details.append({"case_id": c["case_id"], "actual_days": c["actual_days"],
                            "promise_days": c["promise_days"]})

    # --- F09 fee_amount 负值（7 条）---
    f09_pool = [i for i, c in enumerate(base_cases) if c["case_status"] != "已撤销"]
    f09_idx = pick_indices(f09_pool, 7)
    f09_values = [-50, -80, -100, -120, -200, -300, -500]
    f09_details = []
    for i, val in zip(f09_idx, f09_values):
        base_cases[i]["fee_amount"] = Decimal(val).quantize(Decimal("0.01"))
        f09_details.append({"case_id": base_cases[i]["case_id"], "fee_amount": val})

    # --- F07 case_status 出现未登记值「已完成」（14 条；同步移除其「办结」环节以保持汇总一致）---
    f07_idx = pick_indices(completed_pool, 14)
    removed_step_ids: set[str] = set()
    f07_details = []
    for i in f07_idx:
        c = base_cases[i]
        c["case_status"] = "已完成"
        for s in steps_by_case[c["case_id"]]:
            if s["step_name"] == "办结":
                removed_step_ids.add(s["step_id"])
        f07_details.append({"case_id": c["case_id"], "case_status": "已完成"})

    # --- F18 主子表汇总不一致：故障月份 10 条已办结件缺失「办结」环节 ---
    f18_pool = [
        i for i in completed_pool
        if month_key(base_cases[i]["accept_time"].date()) == fault_month
    ]
    f18_idx = pick_indices(f18_pool, 10)
    f18_details = []
    for i in f18_idx:
        c = base_cases[i]
        for s in steps_by_case[c["case_id"]]:
            if s["step_name"] == "办结":
                removed_step_ids.add(s["step_id"])
        f18_details.append({"case_id": c["case_id"]})

    # --- F01 cases.case_id 重复（12 条；复制近 60 天内、晚于评价停更截止点的已办结行，避免评价关联被放大）---
    f01_pool = [
        i for i in completed_pool
        if base_cases[i]["finish_time"] is not None
        and base_cases[i]["finish_time"] > eval_cutoff_ts
        and base_cases[i]["accept_time"] >= cutoff_ts - timedelta(days=60)
    ]
    f01_idx = pick_indices(f01_pool, 12)
    f01_copies: list[dict] = []
    for i in f01_idx:
        f01_copies.append(dict(base_cases[i]))
    # 注意：复制行与源行 case_id 相同，用于触发唯一性规则

    # --- F06 apply_channel 未登记值（35 条：20 条「网上」+ 15 条「APP端」）---
    f06_pool = [i for i in range(n_base) if base_cases[i]["case_status"] != "已撤销"]
    f06_idx = pick_indices(f06_pool, 35)
    f06_details = []
    for j, i in enumerate(f06_idx):
        bad = "网上" if j < 20 else "APP端"
        base_cases[i]["apply_channel"] = bad
        f06_details.append({"case_id": base_cases[i]["case_id"], "apply_channel": bad})

    # 组装 cases 最终列表（基础 + F01 复制行）
    cases = base_cases + f01_copies
    n_cases_total = len(cases)

    # --- F03 cases.region_code 空值率 ~8% ---
    n_region_null = round(0.08 * n_cases_total)
    region_null_positions = set(rng_f.sample(range(n_cases_total), n_region_null))
    for pos in region_null_positions:
        cases[pos]["region_code"] = None

    # 环节最终列表：先剔除被移除的办结环节
    steps = [s for s in steps if s["step_id"] not in removed_step_ids]
    steps_by_case_final: dict[str, list[dict]] = defaultdict(list)
    for s in steps:
        steps_by_case_final[s["case_id"]].append(s)

    # --- F02 case_steps 组合键 (case_id, step_no) 重复（8 条；复制「受理/审核」环节行，不改 step_id 之外字段）---
    f02_candidates = [s for s in steps if s["step_name"] in ("受理", "审核")]
    f02_samples = rng_f.sample(f02_candidates, 8)
    for src in f02_samples:
        next_step_seq += 1
        dup = dict(src)
        dup["step_id"] = f"BZ{next_step_seq:07d}"
        steps.append(dup)

    # --- F16 case_steps 孤儿行（25 条）---
    orphan_step_case_ids: list[str] = []
    for k in range(1, 26):
        next_step_seq += 1
        orphan_case = f"ORPHAN-STEP-{k:04d}"
        orphan_step_case_ids.append(orphan_case)
        st = cutoff_ts - timedelta(days=rng_f.randint(1, 6), hours=rng_f.randint(1, 8))
        en = min(st + timedelta(minutes=rng_f.randint(10, 120)), cutoff_ts)
        steps.append({
            "step_id": f"BZ{next_step_seq:07d}",
            "case_id": orphan_case,
            "step_no": 1,
            "step_name": "受理",
            "step_start_time": st,
            "step_end_time": en,
            "operator_id": f"GW{rng_f.randint(1, 120):04d}",
        })

    # --- F04 case_steps.operator_id 空值率 ~9% ---
    n_steps_total = len(steps)
    n_op_null = round(0.09 * n_steps_total)
    for pos in rng_f.sample(range(n_steps_total), n_op_null):
        steps[pos]["operator_id"] = None

    # --- F11 satisfaction_score 出现 0 / 6（5 条：2 条 0 + 3 条 6）---
    base_eval_count = len(evals)
    f11_idx = rng_f.sample(range(base_eval_count), 5)
    f11_set = set(f11_idx)
    score_bad_values = [0, 0, 6, 6, 6]
    f11_details = []
    for i, val in zip(f11_idx, score_bad_values):
        evals[i]["satisfaction_score"] = val
        f11_details.append({"eval_id": evals[i]["eval_id"], "satisfaction_score": val})

    # --- F17 case_evals 孤儿行（18 条）---
    orphan_eval_case_ids: list[str] = []
    for k in range(1, 19):
        next_eval_seq += 1
        orphan_case = f"ORPHAN-EVAL-{k:04d}"
        orphan_eval_case_ids.append(orphan_case)
        et = eval_cutoff_ts - timedelta(days=rng_f.randint(0, 20), hours=rng_f.randint(1, 10))
        score = rng_f.choices([3, 4, 5], weights=[0.2, 0.35, 0.45], k=1)[0]
        evals.append({
            "eval_id": f"EV{next_eval_seq:06d}",
            "case_id": orphan_case,
            "eval_time": et,
            "satisfaction_score": score,
            "eval_channel": rng_f.choices(EVAL_CHANNELS, weights=[0.35, 0.25, 0.18, 0.22], k=1)[0],
            "comment_tag": SCORE_TO_TAG[score],
        })

    # --- F05 comment_tag 空值率 ~6.5%（仅正常评价行，排除 F11 行与孤儿行）---
    n_evals_total = len(evals)
    n_tag_null = round(0.065 * n_evals_total)
    f05_pool = [i for i in range(base_eval_count) if i not in f11_set]
    f05_idx = rng_f.sample(f05_pool, n_tag_null)
    f05_set = set(f05_idx)
    for i in f05_idx:
        evals[i]["comment_tag"] = None

    # --- F08 comment_tag 未登记值「较满意」（18 条，正常评价行，避开 F11/F05）---
    f08_pool = [i for i in range(base_eval_count) if i not in f11_set and i not in f05_set]
    f08_idx = rng_f.sample(f08_pool, 18)
    f08_details = []
    for i in f08_idx:
        evals[i]["comment_tag"] = "较满意"
        f08_details.append({"eval_id": evals[i]["eval_id"], "comment_tag": "较满意"})

    # ---------- 5. 写 DuckDB ----------
    generated_at = datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
    meta = {
        "as_of_date": as_of.isoformat(),
        "seed": str(seed),
        "generated_at": generated_at,
        "schema_version": SCHEMA_VERSION,
        "generator_version": GENERATOR_VERSION,
        "data_start_date": data_start_iso,
        "data_end_date": (as_of - timedelta(days=1)).isoformat(),
        "disclaimer": DISCLAIMER,
    }
    write_duckdb(out_path, regions, departments, items, cases, steps, evals, meta)

    # ---------- 6. 自检：执行 25 条默认规则，核对故障命中与无误报 ----------
    rules = build_default_rules()
    con = duckdb.connect(str(out_path), read_only=True)
    try:
        rule_results: dict[str, dict] = {}
        for rule in rules:
            res = eval_rule(con, rule, reference_date=as_of)
            rule_results[rule["id"]] = res
        table_counts = {
            "dim_region": con.execute("SELECT COUNT(*) FROM dim_region").fetchone()[0],
            "dim_department": con.execute("SELECT COUNT(*) FROM dim_department").fetchone()[0],
            "dim_item": con.execute("SELECT COUNT(*) FROM dim_item").fetchone()[0],
            "cases": con.execute("SELECT COUNT(*) FROM cases").fetchone()[0],
            "case_steps": con.execute("SELECT COUNT(*) FROM case_steps").fetchone()[0],
            "case_evals": con.execute("SELECT COUNT(*) FROM case_evals").fetchone()[0],
        }
        time_ranges = {
            "cases.accept_time": con.execute("SELECT MIN(accept_time), MAX(accept_time) FROM cases").fetchone(),
            "cases.finish_time": con.execute("SELECT MIN(finish_time), MAX(finish_time) FROM cases").fetchone(),
            "case_steps.step_start_time": con.execute("SELECT MIN(step_start_time), MAX(step_start_time) FROM case_steps").fetchone(),
            "case_evals.eval_time": con.execute("SELECT MIN(eval_time), MAX(eval_time) FROM case_evals").fetchone(),
        }
        dim_checks = {
            "item_types": dict(con.execute("SELECT item_type, COUNT(*) FROM dim_item GROUP BY 1 ORDER BY 2 DESC").fetchall()),
            "channels_normal": dict(con.execute(
                "SELECT apply_channel, COUNT(*) FROM cases WHERE apply_channel IN ('窗口','网上大厅','APP','自助终端') GROUP BY 1"
            ).fetchall()),
            "status_normal": dict(con.execute(
                "SELECT case_status, COUNT(*) FROM cases WHERE case_status IN ('已办结','办理中','已退回','已撤销') GROUP BY 1"
            ).fetchall()),
            "applicant_type": dict(con.execute("SELECT applicant_type, COUNT(*) FROM cases GROUP BY 1").fetchall()),
            "eval_channel": dict(con.execute("SELECT eval_channel, COUNT(*) FROM case_evals GROUP BY 1").fetchall()),
        }
        # 独立核对部分关键计数（不依赖通用规则实现）
        independent = {
            "dup_case_id_extra": con.execute("SELECT COUNT(*) - COUNT(DISTINCT case_id) FROM cases").fetchone()[0],
            "neg_fee_rows": con.execute("SELECT COUNT(*) FROM cases WHERE fee_amount < 0").fetchone()[0],
            "orphan_steps": con.execute("SELECT COUNT(*) FROM case_steps s WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = s.case_id)").fetchone()[0],
            "orphan_evals": con.execute("SELECT COUNT(*) FROM case_evals e WHERE NOT EXISTS (SELECT 1 FROM cases c WHERE c.case_id = e.case_id)").fetchone()[0],
        }
    finally:
        con.close()

    triggered_rule_ids = [r["id"] for r in rules if rule_results[r["id"]]["triggered"]]
    passed_rule_ids = [r["id"] for r in rules if not rule_results[r["id"]]["triggered"]]

    faults_spec = [
        ("F01", "hr_uniq_cases_case_id", "uniqueness", "cases", "case_id", ["case_id"], "high",
         "cases.case_id 存在重复记录：复制 12 条已办结办件（12 个重复键，多出 12 行），用于触发主键唯一性检查。",
         {"duplicate_key_groups": 12, "duplicate_extra_rows": 12}),
        ("F02", "hr_uniq_case_steps_case_step", "uniqueness", "case_steps", None, ["case_id", "step_no"], "high",
         "case_steps 组合键 (case_id, step_no) 重复 8 组：复制 8 条受理/审核环节行（新 step_id），每组的组合键重复多出 1 行。",
         {"duplicate_key_groups": 8, "duplicate_extra_rows": 8}),
        ("F03", "hr_null_cases_region_code", "null_rate", "cases", "region_code", None, "high",
         "cases.region_code 空值率约 8%（按最终 cases 总行数取整 6400 行置 NULL），超过默认阈值 5%。",
         {"null_rows": n_region_null, "rate_expected": round(n_region_null / n_cases_total, 4)}),
        ("F04", "hr_null_case_steps_operator_id", "null_rate", "case_steps", "operator_id", None, "medium",
         "case_steps.operator_id 空值率约 9%（按最终 case_steps 总行数取整置 NULL），超过默认阈值 5%。",
         {"null_rows": n_op_null, "rate_expected": round(n_op_null / n_steps_total, 4)}),
        ("F05", "hr_null_case_evals_comment_tag", "null_rate", "case_evals", "comment_tag", None, "low",
         "case_evals.comment_tag 空值率约 6.5%（正常评价行中置 NULL），超过默认阈值 5%。",
         {"null_rows": n_tag_null, "rate_expected": round(n_tag_null / n_evals_total, 4)}),
        ("F06", "hr_enum_cases_apply_channel", "enum_domain", "cases", "apply_channel", None, "high",
         "cases.apply_channel 出现未登记值：20 行「网上」+ 15 行「APP端」，合计 35 行（登记值域：窗口/网上大厅/APP/自助终端）。",
         {"invalid_rows": 35, "invalid_values": {"网上": 20, "APP端": 15}}),
        ("F07", "hr_enum_cases_case_status", "enum_domain", "cases", "case_status", None, "high",
         "cases.case_status 出现未登记值「已完成」14 行（登记值域：已办结/办理中/已退回/已撤销）；同步移除其「办结」环节，避免干扰跨表汇总检查。",
         {"invalid_rows": 14, "invalid_values": {"已完成": 14}}),
        ("F08", "hr_enum_case_evals_comment_tag", "enum_domain", "case_evals", "comment_tag", None, "medium",
         "case_evals.comment_tag 出现未登记值「较满意」18 行（登记值域：非常满意/满意/基本满意/不满意）。",
         {"invalid_rows": 18, "invalid_values": {"较满意": 18}}),
        ("F09", "hr_range_cases_fee_amount_min", "value_range", "cases", "fee_amount", None, "high",
         "cases.fee_amount 出现负值 7 行（-50/-80/-100/-120/-200/-300/-500），违反非负约束。",
         {"violating_rows": 7}),
        ("F10", "hr_range_cases_actual_days", "value_range", "cases", "actual_days", None, "high",
         "cases.actual_days 异常大值 10 行：5 行置 999，5 行置 promise_days*4+1（超过承诺时限 3 倍）。",
         {"violating_rows": 10}),
        ("F11", "hr_range_case_evals_score", "value_range", "case_evals", "satisfaction_score", None, "medium",
         "case_evals.satisfaction_score 出现越界值 5 行：2 行 0、3 行 6（合法范围 1~5）。",
         {"violating_rows": 5}),
        ("F12", "hr_range_cases_promise_days", "value_range", "cases", "promise_days", None, "high",
         "cases.promise_days 出现 0/负值 4 行（2 行 0、1 行 -1、1 行 -2，选在「办理中」办件）。",
         {"violating_rows": 4}),
        ("F13", "hr_range_cases_time_order", "value_range", "cases", "finish_time", None, "high",
         "cases 时间逻辑异常 6 行：finish_time 早于 accept_time 1~5 天（actual_days 置 0、is_overdue 置「否」）。",
         {"violating_rows": 6}),
        ("F14", "hr_fresh_case_evals_eval_time", "freshness", "case_evals", "eval_time", None, "high",
         f"case_evals 表停更：最新 eval_time 停在 as-of 前 {EVAL_STALE_DAYS} 天（{eval_cutoff_ts.date().isoformat()} 16:00:00），超过默认阈值 7 天。",
         {"stale_days": EVAL_STALE_DAYS}),
        ("F15", "hr_volume_cases_accept_time", "row_volume", "cases", "accept_time", None, "high",
         f"行数波动：cases 在 {fault_month}（as-of 前第 3 个自然月）受理量较前 3 个完整月均值骤降约 55%（降为基线的 45%），超过默认阈值 40%。",
         {"month": fault_month, "drop_ratio_expected": 0.55}),
        ("F16", "hr_cross_case_steps_orphan", "cross_table_consistency", "case_steps", "case_id", None, "high",
         "case_steps 外键孤儿行 25 行：case_id 为 ORPHAN-STEP-0001..0025，不在 cases 表中。",
         {"orphan_rows": 25}),
        ("F17", "hr_cross_case_evals_orphan", "cross_table_consistency", "case_evals", "case_id", None, "medium",
         "case_evals 外键孤儿行 18 行：case_id 为 ORPHAN-EVAL-0001..0018，不在 cases 表中。",
         {"orphan_rows": 18}),
        ("F18", "hr_cross_cases_steps_completed", "cross_table_consistency", "cases", "case_status", None, "high",
         f"主子表汇总不一致：{fault_month} 有 10 条已办结办件在 case_steps 中缺失「办结」环节，导致该月已办结件数与含办结环节办件数相差 10。",
         {"month": fault_month, "diff": 10}),
    ]

    rule_by_id = {r["id"]: r for r in rules}
    expected_triggered = [f[1] for f in faults_spec]
    faults: list[dict] = []
    for (fid, rule_id, rule_type, table, column, key_columns, severity, desc, _intended) in faults_spec:
        rule = rule_by_id[rule_id]
        res = rule_results[rule_id]
        faults.append({
            "id": fid,
            "rule_type": rule_type,
            "table": table,
            "column": column,
            "key_columns": key_columns,
            "severity": severity,
            "description": desc,
            "expected_rule_id": rule_id,
            "default_threshold": rule["threshold"],
            "threshold_semantics": threshold_semantics(rule_type),
            "expected_evidence": res["evidence"],
            "triggered_by_default_rules": res["triggered"],
        })

    # 自检断言
    if not args.skip_verify:
        missing = [r for r in expected_triggered if r not in triggered_rule_ids]
        false_pos = [r for r in triggered_rule_ids if r not in expected_triggered]
        assert not missing, f"自检失败：以下故障未被默认规则检出: {missing}"
        assert not false_pos, f"自检失败：正常数据触发误报: {false_pos}"
        assert independent["dup_case_id_extra"] == 12, independent
        assert independent["neg_fee_rows"] == 7, independent
        assert independent["orphan_steps"] == 25, independent
        assert independent["orphan_evals"] == 18, independent
        # 抽查关键证据计数
        assert rule_results["hr_uniq_cases_case_id"]["evidence"]["duplicate_extra_rows"] == 12
        assert rule_results["hr_uniq_case_steps_case_step"]["evidence"]["duplicate_extra_rows"] == 8
        assert rule_results["hr_enum_cases_apply_channel"]["evidence"]["invalid_rows"] == 35
        assert rule_results["hr_enum_cases_case_status"]["evidence"]["invalid_rows"] == 14
        assert rule_results["hr_enum_case_evals_comment_tag"]["evidence"]["invalid_rows"] == 18
        assert rule_results["hr_range_cases_actual_days"]["evidence"]["violating_rows"] == 10
        assert rule_results["hr_range_case_evals_score"]["evidence"]["violating_rows"] == 5
        assert rule_results["hr_range_cases_promise_days"]["evidence"]["violating_rows"] == 4
        assert rule_results["hr_range_cases_time_order"]["evidence"]["violating_rows"] == 6
        assert rule_results["hr_fresh_case_evals_eval_time"]["evidence"]["stale_days"] == EVAL_STALE_DAYS
        assert rule_results["hr_cross_cases_steps_completed"]["evidence"]["total_abs_diff"] == 10
        assert rule_results["hr_cross_cases_steps_completed"]["evidence"]["mismatched_periods"][0]["period"] == fault_month

    # ---------- 7. 写故障清单 / 默认规则 / 可选 CSV ----------
    by_type = Counter(f["rule_type"] for f in faults)
    faults_doc = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "as_of_date": as_of.isoformat(),
        "seed": seed,
        "disclaimer": DISCLAIMER,
        "summary": {
            "fault_count": len(faults),
            "by_rule_type": dict(sorted(by_type.items())),
            "default_rules_total": len(rules),
            "triggered_issue_count": len(triggered_rule_ids),
            "triggered_rule_ids": triggered_rule_ids,
            "passed_rule_ids": passed_rule_ids,
            "false_positive_rule_ids": [r for r in triggered_rule_ids if r not in expected_triggered],
            "note": "所有 expected_evidence 均由生成后对 DuckDB 实际执行默认规则得出（实测值），非手工填写。",
        },
        "faults": faults,
    }
    faults_path = Path(args.faults_out)
    faults_path.parent.mkdir(parents=True, exist_ok=True)
    faults_path.write_text(json.dumps(faults_doc, ensure_ascii=False, indent=2, default=json_default), encoding="utf-8")

    rules_doc = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "as_of_date": as_of.isoformat(),
        "note": "默认体检规则模板（25 条）。threshold 语义随 rule_type 不同，详见 docs/CONTRACT.md 与 rules[*] 中的说明。",
        "rule_type_threshold_semantics": {rt: threshold_semantics(rt) for rt in RULE_TYPES},
        "rules": rules,
    }
    rules_path = Path(args.rules_out)
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    rules_path.write_text(json.dumps(rules_doc, ensure_ascii=False, indent=2, default=json_default), encoding="utf-8")

    csv_files: list[str] = []
    if args.csv:
        csv_dir = PROJECT_ROOT / "data" / "csv"
        csv_dir.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(out_path), read_only=True)
        try:
            for t in ["dim_region", "dim_department", "dim_item", "cases", "case_steps", "case_evals", "demo_meta"]:
                target = csv_dir / f"{t}.csv"
                con.execute(
                    f"COPY (SELECT * FROM {t}) TO '{target.as_posix()}' (HEADER, DELIMITER ',')"
                )
                csv_files.append(str(target))
        finally:
            con.close()

    # ---------- 8. 摘要输出 ----------
    elapsed = _time.time() - t_start
    print("=" * 72)
    print("政务合成演示库生成完成（全部为合成数据）")
    print(f"  输出文件    : {out_path}")
    print(f"  as_of_date  : {as_of.isoformat()}  | seed: {seed}  | 用时: {elapsed:.2f}s")
    print(f"  数据范围    : {meta['data_start_date']} ~ {meta['data_end_date']}（24 个完整自然月 + 当月至今）")
    print("  表行数      : " + ", ".join(f"{k}={v}" for k, v in table_counts.items()))
    print(f"  默认规则    : {len(rules)} 条，触发 {len(triggered_rule_ids)} 条（问题 {len(triggered_rule_ids)} 个），通过 {len(passed_rule_ids)} 条")
    print(f"  故障清单    : {faults_path}（{len(faults)} 个故障，覆盖 {len(by_type)} 类规则：{dict(by_type)}）")
    print(f"  默认规则模板: {rules_path}")
    print(f"  评价最新时间: {time_ranges['case_evals.eval_time'][1]}")
    print(f"  时间范围核对: cases.accept_time {iso(time_ranges['cases.accept_time'][0])} ~ {iso(time_ranges['cases.accept_time'][1])}")
    if csv_files:
        print(f"  CSV 导出    : {len(csv_files)} 个文件 -> {PROJECT_ROOT / 'data' / 'csv'}")
    print("=" * 72)
    return 0


RULE_TYPES = [
    "null_rate",
    "uniqueness",
    "enum_domain",
    "value_range",
    "freshness",
    "row_volume",
    "cross_table_consistency",
    "diff_consistency",
]


def threshold_semantics(rule_type: str) -> str:
    return {
        "null_rate": "允许的最大空值率（0~1），实际空值率 > threshold 触发，默认 0.05",
        "uniqueness": "允许的重复多余行数（sum(count-1)），实际 > threshold 触发，默认 0",
        "enum_domain": "允许的未登记枚举行数，实际 > threshold 触发，默认 0",
        "value_range": "允许的越界/违规行数，实际 > threshold 触发，默认 0",
        "freshness": "允许的最大停滞天数，stale_days = 基准日期 - max(时间列) 的天数 > threshold 触发，默认 7",
        "row_volume": "允许的最大月度相对偏差（0~1），|当月行数-基线|/基线 > threshold 触发，默认 0.40",
        "cross_table_consistency": "允许的孤儿行数或汇总差值绝对值的最大值，实际 > threshold 触发，默认 0",
        "diff_consistency": "允许的差异行/差异键数量上限，超过即触发，默认 0（由对拍引擎执行）",
    }[rule_type]


if __name__ == "__main__":
    sys.exit(main())
