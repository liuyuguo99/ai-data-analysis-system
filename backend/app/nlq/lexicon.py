"""维度词表：从演示库维表读取区县/部门/事项名，静态登记枚举做兜底与过滤识别。"""
from __future__ import annotations

from typing import Any

from .. import config, storage

# 演示库不可用时的兜底（与 data/demo_dictionary.md 一致）
_FALLBACK_REGIONS = [
    ("云河区", "QC01"),
    ("青禾区", "QC02"),
    ("星澜区", "QC03"),
    ("栖溪区", "QC04"),
    ("望川区", "QC05"),
    ("松泉区", "QC06"),
    ("青岚县", "XQ01"),
    ("云岭县", "XQ02"),
]
_FALLBACK_DEPTS = [
    ("市场准入科", "BM01"),
    ("项目服务科", "BM02"),
    ("社会事务科", "BM03"),
    ("规划建设科", "BM04"),
    ("交通城管科", "BM05"),
    ("农林水利科", "BM06"),
    ("文教卫生科", "BM07"),
    ("公共资源交易科", "BM08"),
    ("应急管理科", "BM09"),
    ("综合审批科", "BM10"),
]
_FALLBACK_ITEM_TYPES = ["行政许可", "公共服务", "行政确认", "其他行政权力"]

CHANNELS = ["网上大厅", "APP", "自助终端", "窗口"]
APPLICANT_TYPES = ["自然人", "法人"]
EVAL_CHANNELS = ["窗口评价器", "网上大厅", "短信", "APP"]

DIM_NAMES = {
    "region": "区县",
    "dept": "部门",
    "item": "事项",
    "item_type": "事项类型",
    "channel": "申请渠道",
    "applicant_type": "申请人类型",
    "eval_channel": "评价渠道",
}

_CACHE: dict[str, Any] = {}


def _cache_key() -> tuple[str, int | None]:
    try:
        st = config.DEMO_DB_PATH.stat()
        return str(config.DEMO_DB_PATH), st.st_mtime_ns
    except Exception:
        return str(config.DEMO_DB_PATH), None


def load_lexicon() -> dict[str, Any]:
    """返回维度值词表：
    regions / depts / items: [(显示名, 编码), ...]；item_types/channels/applicant_types/eval_channels: [str]。
    """
    key = _cache_key()
    if _CACHE.get("key") == key and isinstance(_CACHE.get("data"), dict):
        return _CACHE["data"]

    data: dict[str, Any] = {
        "regions": list(_FALLBACK_REGIONS),
        "depts": list(_FALLBACK_DEPTS),
        "items": [],
        "item_types": list(_FALLBACK_ITEM_TYPES),
        "channels": list(CHANNELS),
        "applicant_types": list(APPLICANT_TYPES),
        "eval_channels": list(EVAL_CHANNELS),
    }
    try:
        con = storage.get_demo_conn(read_only=True)
        try:
            regions = con.execute(
                "SELECT region_code, region_name FROM dim_region ORDER BY region_code"
            ).fetchall()
            if regions:
                data["regions"] = [(str(r[1]), str(r[0])) for r in regions if r[0] and r[1]]
            depts = con.execute(
                "SELECT dept_code, dept_name FROM dim_department ORDER BY dept_code"
            ).fetchall()
            if depts:
                data["depts"] = [(str(r[1]), str(r[0])) for r in depts if r[0] and r[1]]
            items = con.execute(
                "SELECT item_code, item_name FROM dim_item ORDER BY item_code"
            ).fetchall()
            if items:
                data["items"] = [(str(r[1]), str(r[0])) for r in items if r[0] and r[1]]
            item_types = con.execute(
                "SELECT DISTINCT item_type FROM dim_item "
                "WHERE item_type IS NOT NULL ORDER BY 1"
            ).fetchall()
            if item_types:
                data["item_types"] = [str(r[0]) for r in item_types if r[0]]
            channels = con.execute(
                "SELECT DISTINCT apply_channel FROM cases WHERE apply_channel IS NOT NULL"
            ).fetchall()
            registered = set(CHANNELS)
            extra = sorted(str(r[0]) for r in channels if r[0] in registered)
            if extra:
                data["channels"] = extra
        finally:
            con.close()
    except Exception:
        pass

    _CACHE["key"] = key
    _CACHE["data"] = data
    return data
