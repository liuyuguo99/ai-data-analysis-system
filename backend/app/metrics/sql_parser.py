"""SQL 脚本导入解析（确定性规则，sqlglot DuckDB 方言）。

对应 docs/CONTRACT.md §4.3 import-sql、§5.1.4 MetricDraft：
- 支持分号分隔的多条语句，逐条解析；非 SELECT / 解析失败 / 含子查询或 CTE 的语句跳过并 warning；
- 只产出草案（dict），不写 metrics；由 service 写入 sql_imports；
- 无法识别的部分明确给 warning（不瞎猜），必要时降低 confidence。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .validation import short_error

# 可识别的维度列（契约 §4.3：region_code→region、dept_code→dept、item_code→item、
# item_type→item_type、apply_channel→channel、applicant_type→applicant_type、eval_channel→eval_channel）
KNOWN_DIMENSION_COLUMNS: dict[str, dict[str, Any]] = {
    "region_code": {
        "code": "region", "name": "区县", "dim_table": "dim_region", "dim_pk": "region_code",
        "fk": "region_code", "field": "dim_region.region_code", "label_field": "dim_region.region_name",
        "source_table": "cases",
    },
    "dept_code": {
        "code": "dept", "name": "部门", "dim_table": "dim_department", "dim_pk": "dept_code",
        "fk": "dept_code", "field": "dim_department.dept_code", "label_field": "dim_department.dept_name",
        "source_table": "cases",
    },
    "item_code": {
        "code": "item", "name": "事项", "dim_table": "dim_item", "dim_pk": "item_code",
        "fk": "item_code", "field": "dim_item.item_code", "label_field": "dim_item.item_name",
        "source_table": "cases",
    },
    "item_type": {
        "code": "item_type", "name": "事项类型", "dim_table": "dim_item", "dim_pk": "item_code",
        "fk": "item_code", "field": "dim_item.item_type", "label_field": "dim_item.item_type",
        "source_table": "cases",
    },
    "apply_channel": {
        "code": "channel", "name": "申请渠道", "dim_table": None, "dim_pk": None,
        "fk": None, "field": "cases.apply_channel", "label_field": None, "source_table": "cases",
    },
    "applicant_type": {
        "code": "applicant_type", "name": "申请人类型", "dim_table": None, "dim_pk": None,
        "fk": None, "field": "cases.applicant_type", "label_field": None, "source_table": "cases",
    },
    "eval_channel": {
        "code": "eval_channel", "name": "评价渠道", "dim_table": None, "dim_pk": None,
        "fk": None, "field": "case_evals.eval_channel", "label_field": None, "source_table": "case_evals",
    },
}

TIME_COLUMN_NAMES = {
    "accept_time", "finish_time", "eval_time", "step_start_time", "step_end_time",
}
TIME_COLUMN_SUFFIXES = ("_time", "_at", "_date", "_timestamp")
GENERIC_ALIASES = {
    "value", "val", "cnt", "count", "total", "num", "number", "metric", "result", "amount",
    "sum", "avg", "rate", "ratio", "month", "year", "day", "week", "quarter", "period", "time",
}

_MISSING = object()


def split_sql_statements(sql: str) -> list[str]:
    """按分号切分 SQL（忽略字符串/引号/注释内的分号），返回非空语句列表。"""
    stmts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    quote: str | None = None
    while i < n:
        ch = sql[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                if i + 1 < n and sql[i + 1] == quote:  # 转义的重复引号
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            if j == -1:
                buf.append(sql[i:])
                i = n
            else:
                buf.append(sql[i:j + 1])
                i = j + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            if j == -1:
                buf.append(sql[i:])
                i = n
            else:
                buf.append(sql[i:j + 2])
                i = j + 2
            continue
        if ch == ";":
            stmts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        stmts.append("".join(buf))
    return [s.strip() for s in stmts if s.strip()]


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _is_time_column_name(name: str) -> bool:
    low = (name or "").lower()
    return low in TIME_COLUMN_NAMES or low.endswith(TIME_COLUMN_SUFFIXES) or low in {"date", "time", "timestamp", "month", "day"}


def _is_time_expr(node: exp.Expression | None) -> bool:
    """判断表达式是否为显式时间表达式（DATE/TIMESTAMP cast、CURRENT_DATE、INTERVAL 等）。"""
    if node is None:
        return False
    node = _unwrap(node)
    if isinstance(node, (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime, exp.Interval)):
        return True
    if isinstance(node, exp.Cast):
        to_type = node.args.get("to")
        if isinstance(to_type, exp.DataType):
            sql = to_type.sql(dialect="duckdb").upper()
            if any(k in sql for k in ("TIMESTAMP", "DATE", "DATETIME")):
                return True
        return False
    if isinstance(node, (exp.Sub, exp.Add)):
        return _is_time_expr(node.this) or _is_time_expr(node.expression)
    return False


def _extract_trunc_columns(expr: exp.Expression) -> list[exp.Column]:
    """抽取 date_trunc / strftime 等时间截断表达式中的时间列。"""
    out: list[exp.Column] = []
    for node in expr.walk():
        if isinstance(node, (exp.TimestampTrunc, exp.DateTrunc, exp.TimeToStr)):
            inner = node.this
            if isinstance(inner, exp.Column):
                out.append(inner)
        elif isinstance(node, exp.Anonymous):
            fname = (node.name or "").lower()
            if fname in {"date_trunc", "time_bucket", "window", "strftime"}:
                for arg in node.expressions:
                    if isinstance(arg, exp.Column):
                        out.append(arg)
                        break
    return out


@dataclass
class _Ctx:
    base_table: str
    alias_map: dict[str, str]
    source_tables: list[str]
    schema: dict[str, set[str]] | None
    warnings: list[str] = field(default_factory=list)

    def add_warning(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def resolve(self, col: exp.Column) -> tuple[str | None, str]:
        """解析列的真实表名（展开别名/按 schema 推断无前缀列）。失败时返回 (None, 列名) 并记 warning。"""
        name = col.name
        if col.table:
            return self.alias_map.get(col.table, col.table), name
        if self.schema is not None:
            hits = [t for t in self.source_tables if name in self.schema.get(t, set())]
            if len(hits) == 1:
                return hits[0], name
            if len(hits) > 1:
                self.add_warning(f"列 {name} 在多个表中存在（{'、'.join(hits)}），无法唯一归属")
                return None, name
            self.add_warning(f"列 {name} 未在已识别表中找到")
            return None, name
        return self.base_table, name


def _normalize_expr(expr: exp.Expression, ctx: _Ctx) -> exp.Expression:
    """把表达式中的列名展开别名、补全表前缀（用于 formula / join on 输出）。"""

    def transform(node: exp.Expression) -> exp.Expression:
        if not isinstance(node, exp.Column):
            return node
        table_part = node.table
        name = node.name
        if table_part:
            real = ctx.alias_map.get(table_part, table_part)
            if real != table_part:
                return exp.column(name, table=real)
            return node
        if ctx.schema is not None:
            hits = [t for t in ctx.source_tables if name in ctx.schema.get(t, set())]
            if len(hits) == 1:
                return exp.column(name, table=hits[0])
            if len(hits) > 1:
                ctx.add_warning(
                    f"列 {name} 在多个表中存在（{'、'.join(hits)}），已按主表 {ctx.base_table} 补全前缀，请确认"
                )
            else:
                ctx.add_warning(f"列 {name} 未在已识别表中找到，已按主表 {ctx.base_table} 补全前缀，请确认")
            return exp.column(name, table=ctx.base_table)
        return exp.column(name, table=ctx.base_table)

    return expr.copy().transform(transform)


def _literal_value(node: exp.Expression | None) -> Any:
    if node is None:
        return _MISSING
    node = _unwrap(node)
    if isinstance(node, exp.Literal):
        if node.is_string:
            return str(node.this)
        raw = str(node.this)
        try:
            f = float(raw)
        except (TypeError, ValueError):
            return str(node.this)
        if "." in raw or "e" in raw.lower():
            return f
        return int(raw)
    if isinstance(node, exp.Neg):
        inner = _literal_value(node.this)
        if isinstance(inner, (int, float)) and not isinstance(inner, bool):
            return -inner
        return _MISSING
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, exp.Cast):
        return _literal_value(node.this)
    return _MISSING


def _flatten_and(node: exp.Expression) -> list[exp.Expression]:
    node = _unwrap(node)
    if isinstance(node, exp.And):
        return _flatten_and(node.this) + _flatten_and(node.expression)
    return [node]


def _parse_where_predicate(
    node: exp.Expression,
    ctx: _Ctx,
    filters: list[dict[str, Any]],
    time_cols: list[exp.Column],
    negate: bool = False,
) -> None:
    node = _unwrap(node)
    if isinstance(node, exp.Not):
        inner = _unwrap(node.this)
        if isinstance(inner, (exp.Or, exp.Between, exp.Like, exp.ILike)):
            ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）无法自动转换，未计入固定过滤，请手动补充")
            return
        _parse_where_predicate(inner, ctx, filters, time_cols, negate=not negate)
        return
    if isinstance(node, exp.Or):
        ctx.add_warning(f"WHERE 中的 OR 条件（{node.sql(dialect='duckdb')}）无法自动拆分为固定过滤，请手动补充")
        return
    if isinstance(node, exp.And):
        _parse_where_predicate(node.this, ctx, filters, time_cols, negate)
        _parse_where_predicate(node.expression, ctx, filters, time_cols, negate)
        return
    if isinstance(node, (exp.Boolean, exp.Null)):
        return

    comparison_ops: dict[type, str] = {
        exp.EQ: "eq", exp.NEQ: "ne", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte",
    }
    flip = {"eq": "eq", "ne": "ne", "gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte"}
    negate_flip = {"eq": "ne", "ne": "eq", "gt": "lte", "gte": "lt", "lt": "gte", "lte": "gt"}

    for cls, op_code in comparison_ops.items():
        if isinstance(node, cls):
            left = _unwrap(node.this)
            right = _unwrap(node.expression)
            op = op_code
            if not isinstance(left, exp.Column) and isinstance(right, exp.Column):
                left, right = right, left
                op = flip[op]
            if not isinstance(left, exp.Column):
                ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）不是字段比较，未计入固定过滤")
                return
            if negate:
                op = negate_flip[op]
            resolved_table, col_name = ctx.resolve(left)
            if resolved_table is None:
                return
            if _is_time_column_name(col_name) or _is_time_expr(right):
                time_cols.append(left)
                return
            val = _literal_value(right)
            if val is _MISSING:
                ctx.add_warning(
                    f"WHERE 条件（{node.sql(dialect='duckdb')}）右侧不是常量，未计入固定过滤，请手动补充"
                )
                return
            if val is None:
                if op == "eq":
                    op = "is_null"
                elif op == "ne":
                    op = "not_null"
                else:
                    ctx.add_warning(
                        f"WHERE 条件（{node.sql(dialect='duckdb')}）无法自动转换，未计入固定过滤，请手动补充"
                    )
                    return
            filters.append({
                "field": f"{resolved_table}.{col_name}",
                "op": op,
                "value": val,
                "semantic": "来自 WHERE 条件",
            })
            return

    if isinstance(node, exp.In):
        col = _unwrap(node.this)
        if not isinstance(col, exp.Column):
            ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）左侧不是字段，未计入固定过滤")
            return
        resolved_table, col_name = ctx.resolve(col)
        if resolved_table is None:
            return
        if _is_time_column_name(col_name):
            time_cols.append(col)
            return
        vals: list[Any] = []
        for e in node.expressions:
            v = _literal_value(e)
            if v is _MISSING or v is None:
                ctx.add_warning(f"WHERE IN 条件包含非常量值，未计入固定过滤：{node.sql(dialect='duckdb')}")
                return
            vals.append(v)
        if not vals:
            ctx.add_warning(f"WHERE IN 条件为空，未计入固定过滤：{node.sql(dialect='duckdb')}")
            return
        filters.append({
            "field": f"{resolved_table}.{col_name}",
            "op": "not_in" if negate else "in",
            "value": vals,
            "semantic": "来自 WHERE 条件",
        })
        return

    if isinstance(node, exp.Between):
        if negate:
            ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）无法自动转换，未计入固定过滤，请手动补充")
            return
        col = _unwrap(node.this)
        if not isinstance(col, exp.Column):
            ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）左侧不是字段，未计入固定过滤")
            return
        resolved_table, col_name = ctx.resolve(col)
        if resolved_table is None:
            return
        low_node = node.args.get("low")
        high_node = node.args.get("high")
        if _is_time_column_name(col_name) or _is_time_expr(low_node) or _is_time_expr(high_node):
            time_cols.append(col)
            return
        low = _literal_value(low_node)
        high = _literal_value(high_node)
        if low is _MISSING or high is _MISSING:
            ctx.add_warning(f"WHERE BETWEEN 条件包含非常量值，未计入固定过滤：{node.sql(dialect='duckdb')}")
            return
        filters.append({
            "field": f"{resolved_table}.{col_name}",
            "op": "between",
            "value": [low, high],
            "semantic": "来自 WHERE 条件",
        })
        return

    if isinstance(node, exp.Is):
        col = _unwrap(node.this)
        rhs = _unwrap(node.expression)
        if not isinstance(col, exp.Column) or not isinstance(rhs, exp.Null):
            ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）无法自动转换，未计入固定过滤，请手动补充")
            return
        resolved_table, col_name = ctx.resolve(col)
        if resolved_table is None:
            return
        filters.append({
            "field": f"{resolved_table}.{col_name}",
            "op": "not_null" if negate else "is_null",
            "value": None,
            "semantic": "来自 WHERE 条件",
        })
        return

    if isinstance(node, (exp.Like, exp.ILike, exp.RegexpLike)):
        ctx.add_warning(f"WHERE 中的模糊匹配条件（{node.sql(dialect='duckdb')}）未自动抽取为固定过滤，请手动补充")
        return

    ctx.add_warning(f"WHERE 条件（{node.sql(dialect='duckdb')}）无法自动转换为固定过滤，请手动补充")


def _derive_name(filename: str | None, agg_alias: str, base_table: str) -> tuple[str, bool]:
    name = ""
    meaningful = False
    if isinstance(filename, str) and filename.strip():
        base = os.path.basename(filename.strip().replace("\\", "/"))
        stem = os.path.splitext(base)[0].strip()
        if stem:
            name = stem
            meaningful = True
    if not name and isinstance(agg_alias, str):
        a = agg_alias.strip()
        if a and a != "*" and a.lower() not in GENERIC_ALIASES:
            name = a
            meaningful = True
    if not name:
        name = f"{base_table}_指标"
        meaningful = False
    return name[:100], meaningful


def _dimension_joins(
    base_table: str,
    spec: dict[str, Any],
) -> list[dict[str, str]] | None:
    """按主表构造维度关联（case_evals/case_steps 先经 case_id 关联 cases；维表用 LEFT JOIN 语义）。"""
    source_table = spec["source_table"]
    dim_table = spec.get("dim_table")
    joins: list[dict[str, str]] = []
    if base_table != source_table:
        if base_table == "case_evals" and source_table == "cases":
            joins.append({"table": "cases", "on": "case_evals.case_id = cases.case_id"})
        elif base_table == "case_steps" and source_table == "cases":
            joins.append({"table": "cases", "on": "case_steps.case_id = cases.case_id"})
        else:
            return None
    if dim_table:
        joins.append({
            "table": dim_table,
            "on": f"{source_table}.{spec['fk']} = {dim_table}.{spec['dim_pk']}",
        })
    return joins


def _build_dimension(spec: dict[str, Any], base_table: str, col_name: str, ctx: _Ctx) -> dict[str, Any] | None:
    joins = _dimension_joins(base_table, spec)
    if joins is None:
        ctx.add_warning(
            f"无法从主表 {base_table} 推断维度 {spec['code']} 的关联路径，未映射为维度，请确认前手动补充"
        )
        return None
    if spec.get("dim_table"):
        field = spec["field"]
    else:
        field = f"{spec['source_table']}.{col_name}"
    return {
        "code": spec["code"],
        "name": spec["name"],
        "field": field,
        "label_field": spec.get("label_field"),
        "joins": joins,
    }


def _build_draft(
    tree: exp.Select,
    stmt_text: str,
    filename: str | None,
    schema: dict[str, set[str]] | None,
    draft_id: str,
) -> tuple[dict[str, Any] | None, str | None]:
    from_node = tree.args.get("from_") or tree.args.get("from")
    if from_node is None or not isinstance(from_node.this, exp.Table):
        return None, "未识别到 FROM 主表"
    base_table_node = from_node.this
    base_table = base_table_node.name
    if not base_table:
        return None, "无法识别 FROM 主表名"

    alias_map: dict[str, str] = {}
    if base_table_node.alias:
        alias_map[base_table_node.alias] = base_table
    source_tables: list[str] = [base_table]
    join_items: list[tuple[exp.Join, str]] = []
    for j in tree.args.get("joins") or []:
        tn = j.this
        if not isinstance(tn, exp.Table):
            return None, "JOIN 对象不是数据表"
        tname = tn.name
        if not tname:
            return None, "无法识别 JOIN 表名"
        if tn.alias:
            alias_map[tn.alias] = tname
        join_items.append((j, tname))
        if tname not in source_tables:
            source_tables.append(tname)

    ctx = _Ctx(
        base_table=base_table,
        alias_map=alias_map,
        source_tables=source_tables,
        schema=schema,
        warnings=[],
    )
    if schema is None:
        ctx.add_warning("无法读取演示库表结构，字段归属默认按主表推断，请确认")
    else:
        if base_table not in schema:
            ctx.add_warning(f"主表 {base_table} 不在演示库/已导入表中，请确认")
        for _, t in join_items:
            if t not in schema:
                ctx.add_warning(f"关联表 {t} 不在演示库/已导入表中，请确认")

    # ---- JOIN 处理：INNER JOIN → base_joins；LEFT JOIN 留给维度映射 ----
    base_joins: list[dict[str, str]] = []
    left_join_tables: list[str] = []
    for j, tname in join_items:
        kind = str(j.args.get("kind") or "").upper()
        side = str(j.args.get("side") or "").upper()
        on_expr = j.args.get("on")
        if side == "LEFT":
            left_join_tables.append(tname)
            continue
        if side in ("RIGHT", "FULL", "CROSS", "SEMI", "ANTI") or kind not in ("", "INNER") or on_expr is None:
            joined = " ".join(x for x in (side, kind) if x) or "特殊"
            ctx.add_warning(f"检测到 {joined} JOIN {tname}，未纳入 base_joins（仅支持 INNER JOIN），请确认")
            continue
        on_sql = _normalize_expr(on_expr, ctx).sql(dialect="duckdb")
        base_joins.append({"table": tname, "on": on_sql})

    # ---- SELECT 表达式：聚合公式、时间截断列、别名表 ----
    select_exprs = list(tree.expressions)
    select_alias_map: dict[str, exp.Expression] = {}
    trunc_cols: list[exp.Column] = []
    for e in select_exprs:
        inner = e.this if isinstance(e, exp.Alias) else e
        if isinstance(e, exp.Alias) and e.alias:
            select_alias_map[e.alias] = inner
        trunc_cols.extend(_extract_trunc_columns(inner))

    agg_candidates: list[tuple[int, exp.Expression, exp.Expression]] = []
    for idx, e in enumerate(select_exprs):
        inner = e.this if isinstance(e, exp.Alias) else e
        if any(isinstance(n, exp.AggFunc) for n in inner.walk()):
            agg_candidates.append((idx, e, inner))

    formula = ""
    formula_alias = ""
    if not agg_candidates:
        ctx.add_warning("未识别到聚合表达式（COUNT/SUM/AVG/MIN/MAX 等），请在确认前手动填写 formula")
    else:
        chosen = agg_candidates[0]
        if len(agg_candidates) > 1:
            preferred = None
            for cand in agg_candidates:
                if isinstance(cand[1], exp.Alias) and (cand[1].alias or "").lower() in {
                    "value", "cnt", "count", "total", "metric", "val",
                }:
                    preferred = cand
                    break
            chosen = preferred or agg_candidates[0]
            ctx.add_warning(
                f"检测到 {len(agg_candidates)} 个聚合表达式，已选择第 {chosen[0] + 1} 个作为 formula，其余可在确认前调整"
            )
        _, expr_node, inner = chosen
        if isinstance(expr_node, exp.Alias):
            formula_alias = expr_node.alias or ""
        if any(isinstance(n, exp.Window) for n in inner.walk()):
            ctx.add_warning("检测到窗口函数（OVER），口径公式仅支持聚合表达式，请确认")
        formula = _normalize_expr(inner, ctx).sql(dialect="duckdb").strip()

    # ---- WHERE 条件：抽取固定过滤 + 时间范围列 ----
    filters: list[dict[str, Any]] = []
    where_time_cols: list[exp.Column] = []
    where = tree.args.get("where")
    if where is not None:
        for pred in _flatten_and(where.this):
            _parse_where_predicate(pred, ctx, filters, where_time_cols)

    # ---- GROUP BY：已知维度列映射为 Dimension；时间表达式不计维度 ----
    dimensions: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    group_time_cols: list[exp.Column] = []
    group = tree.args.get("group")
    if group is not None:
        for gexpr in group.expressions:
            raw = _unwrap(gexpr)
            target_node: exp.Expression | None = None
            if isinstance(raw, exp.Literal) and raw.is_number and "." not in str(raw.this):
                try:
                    pos = int(str(raw.this))
                except ValueError:
                    pos = 0
                if 1 <= pos <= len(select_exprs):
                    tgt = select_exprs[pos - 1]
                    target_node = tgt.this if isinstance(tgt, exp.Alias) else tgt
                else:
                    ctx.add_warning(f"GROUP BY 位置 {pos} 超出 SELECT 列表范围，已忽略")
                    continue
            elif isinstance(raw, exp.Column) and not raw.table and raw.name in select_alias_map:
                target_node = select_alias_map[raw.name]
            else:
                target_node = raw

            if target_node is None:
                continue
            if isinstance(target_node, exp.Alias):
                target_node = target_node.this
            trunc_in_group = _extract_trunc_columns(target_node)
            if trunc_in_group:
                group_time_cols.extend(trunc_in_group)
                continue
            if isinstance(target_node, exp.Column):
                if _is_time_column_name(target_node.name):
                    group_time_cols.append(target_node)
                    continue
                resolved_table, col_name = ctx.resolve(target_node)
                if resolved_table is None:
                    continue
                qualified = f"{resolved_table}.{col_name}"
                spec = KNOWN_DIMENSION_COLUMNS.get(col_name)
                if spec is None:
                    ctx.add_warning(f"GROUP BY 列 {qualified} 不是已知维度字段，未映射为维度，请确认前手动补充")
                    continue
                if spec["code"] in seen_codes:
                    continue
                dim = _build_dimension(spec, base_table, col_name, ctx)
                if dim is not None:
                    seen_codes.add(spec["code"])
                    dimensions.append(dim)
                continue
            ctx.add_warning(
                f"GROUP BY 表达式（{target_node.sql(dialect='duckdb')}）不是已知维度列，未映射为维度"
            )

    consumed_join_tables = {
        j["table"] for d in dimensions for j in d["joins"]
    }
    for tname in left_join_tables:
        if tname not in consumed_join_tables:
            ctx.add_warning(f"LEFT JOIN 表 {tname} 未映射为维度，请在确认前手动补充维度关联")

    # ---- 时间字段：date_trunc 优先，其次 WHERE 时间比较，再其次 GROUP BY 时间列 ----
    resolved_time: list[str] = []
    for c in list(trunc_cols) + list(where_time_cols) + list(group_time_cols):
        table, col_name = ctx.resolve(c)
        if table is None:
            table = base_table
        qualified = f"{table}.{col_name}"
        if qualified not in resolved_time:
            resolved_time.append(qualified)

    time_field: str | None = None
    if not resolved_time:
        ctx.add_warning("未识别到时间字段（date_trunc 或 WHERE 时间比较），请在确认前手动补充")
    else:
        time_field = resolved_time[0]
        if len(resolved_time) > 1:
            ctx.add_warning(f"识别到多个时间字段候选（{'、'.join(resolved_time)}），已选择 {time_field}，请确认")
        t_table, t_col = time_field.split(".", 1)
        allowed_time_tables = {base_table} | {j["table"] for j in base_joins}
        if t_table not in allowed_time_tables:
            ctx.add_warning(f"时间字段 {time_field} 不属于主表或强制关联表（base_joins），请确认")
        elif schema is not None and t_table in schema and t_col not in schema[t_table]:
            ctx.add_warning(f"时间字段 {time_field} 的列不存在，请确认")

    # ---- 名称与置信度 ----
    name, meaningful_name = _derive_name(filename, formula_alias, base_table)
    if not meaningful_name:
        ctx.add_warning("未从文件名或聚合别名识别到指标名称，已使用默认名称，请确认")

    warnings = list(ctx.warnings)
    score = 1.0
    if not formula:
        score -= 0.30
    if not time_field:
        score -= 0.15
    if not meaningful_name:
        score -= 0.10
    if schema is None:
        score -= 0.05
    score -= 0.05 * len(warnings)
    confidence = round(max(0.10, min(1.0, score)), 2)

    draft = {
        "draft_id": draft_id,
        "name": name,
        "aliases": [name],
        "definition": "由 SQL 导入自动生成的草案，请人工确认业务含义。",
        "base_table": base_table,
        "base_joins": base_joins,
        "dimensions": dimensions,
        "filters": filters,
        "time_field": time_field,
        "formula": formula,
        "source_sql": stmt_text,
        "source_tables": source_tables,
        "owner": "owner",
        "status": "draft",
        "unit": None,
        "is_additive": None,
        "precision": None,
        "confidence": confidence,
        "warnings": warnings,
        "parser": "rule",
        "raw_sql": stmt_text,
    }
    return draft, None


def parse_sql_script(
    sql: str,
    filename: str | None = None,
    schema: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """解析 SQL 脚本（可多语句），返回 {"drafts", "warnings", "statements_total", "skipped"}。"""
    statements = split_sql_statements(sql)
    outer_warnings: list[str] = []
    drafts: list[dict[str, Any]] = []
    skipped = 0
    for idx, stmt in enumerate(statements, start=1):
        try:
            tree = sqlglot.parse_one(stmt, read="duckdb")
        except ParseError as exc:
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句解析失败，已跳过：{short_error(exc)}")
            continue
        except Exception as exc:  # noqa: BLE001
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句解析失败，已跳过：{short_error(exc)}")
            continue
        if tree is None:
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句无法解析，已跳过")
            continue
        if not isinstance(tree, exp.Select):
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句不是 SELECT 查询（{type(tree).__name__}），已跳过")
            continue
        if tree.args.get("with_") is not None or tree.args.get("with") is not None or any(
            isinstance(n, exp.CTE) for n in tree.walk()
        ):
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句包含 WITH/CTE，暂不支持自动解析，已跳过")
            continue
        if any(isinstance(n, exp.Subquery) for n in tree.walk()):
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句包含子查询，暂不支持自动拆分，已跳过")
            continue
        draft, err = _build_draft(tree, stmt, filename, schema, f"draft_{len(drafts) + 1}")
        if draft is None:
            skipped += 1
            outer_warnings.append(f"第 {idx} 条语句无法生成草案，已跳过：{err or '未知原因'}")
            continue
        # 同一脚本多条语句共用 filename 时自动去重名称，避免确认入库时重名冲突
        used_names = {str(d["name"]).strip().casefold() for d in drafts}
        base_name = draft["name"]
        candidate = base_name
        suffix = len(drafts) + 1
        while candidate.strip().casefold() in used_names:
            candidate = f"{base_name}_{suffix}"[:100]
            suffix += 1
        if candidate != base_name:
            draft["name"] = candidate
            draft["aliases"] = [candidate]
        drafts.append(draft)
    return {
        "drafts": drafts,
        "warnings": outer_warnings,
        "statements_total": len(statements),
        "skipped": skipped,
    }
