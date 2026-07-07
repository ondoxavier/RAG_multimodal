"""
Controlled SQL compiler.

This module converts a planned intent into safe SQL strings.
It does NOT allow free-form SQL generation.

Compatible with schema_registry.py:
- SCHEMA_REGISTRY
- JOIN_GRAPH via planning layer
- default_select
- typed columns
- allowed query modes / operators / aggregations
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional

from .config import DEFAULT_LIMIT, MAX_LIMIT
from .schema_registry import (
    SCHEMA_REGISTRY,
    ALLOWED_OPERATORS,
    ALLOWED_QUERY_MODES,
    ALLOWED_AGGREGATIONS,
    get_columns,
    is_date_column,
    is_numeric_column,
)


class SQLValidationError(Exception):
    """Raised when an intent cannot be safely compiled."""
    pass


# -----------------------------------------------------------------------------
# Basic quoting / formatting helpers
# -----------------------------------------------------------------------------
def quote_literal(value: Any) -> str:
    """
    Safely quote a literal value for SQL.
    """
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"


def quote_ident(name: str) -> str:
    """
    Safely quote a SQL identifier.
    """
    return f'"{str(name).replace(chr(34), chr(34) * 2)}"'


def format_table_reference(table_name: str) -> str:
    """
    Format schema-qualified or simple table names.
    Example:
    - public.md_table -> "public"."md_table"
    - md_table -> "md_table"
    """
    if "." in table_name:
        schema_name, table_only = table_name.split(".", 1)
        return f"{quote_ident(schema_name)}.{quote_ident(table_only)}"
    return quote_ident(table_name)


# -----------------------------------------------------------------------------
# Validation helpers
# -----------------------------------------------------------------------------
def validate_table(table: str) -> None:
    """
    Validate that a table exists in SCHEMA_REGISTRY.
    """
    normalized = str(table).strip().upper()
    if normalized not in SCHEMA_REGISTRY:
        raise SQLValidationError(
            f"Unauthorized table: {table}. Available tables: {list(SCHEMA_REGISTRY.keys())}"
        )


def validate_column(table: str, column: str) -> None:
    """
    Validate that a column exists in the given table.
    """
    table = str(table).strip().upper()
    validate_table(table)
    if column not in get_columns(table):
        raise SQLValidationError(f"Unauthorized column: {table}.{column}")


def validate_query_mode(query_mode: str) -> None:
    """
    Validate that a query mode is allowed.
    """
    if query_mode not in ALLOWED_QUERY_MODES:
        raise SQLValidationError(f"Unauthorized query mode: {query_mode}")


def _safe_limit(value: Any) -> int:
    """
    Bound a limit value between 1 and MAX_LIMIT.
    """
    try:
        parsed = int(value)
    except Exception:
        parsed = DEFAULT_LIMIT
    return max(1, min(parsed, MAX_LIMIT))


# -----------------------------------------------------------------------------
# Intent normalization helpers
# -----------------------------------------------------------------------------
def _alias_map(tables: List[str]) -> Dict[str, str]:
    """
    Build deterministic aliases for tables.
    Example:
    ["MD", "SO"] -> {"MD": "t1", "SO": "t2"}
    """
    tables = [str(t).strip().upper() for t in tables]
    return {table: f"t{idx}" for idx, table in enumerate(tables, start=1)}


def _normalize_column_item(item: Any, default_table: str) -> Dict[str, str]:
    """
    Accept either:
    - {"table": "MD", "column": "PartNumber"}
    - "PartNumber"
    and normalize to dict.
    """
    default_table = str(default_table).strip().upper()

    if isinstance(item, dict):
        table = str(item.get("table", default_table)).strip().upper()
        column = item.get("column")
        if not column:
            raise SQLValidationError(f"Invalid column specification: {item}")
        return {"table": table, "column": column}

    if isinstance(item, str):
        return {"table": default_table, "column": item}

    raise SQLValidationError(f"Invalid column specification: {item}")


def _normalize_filter_item(item: Dict[str, Any], default_table: str) -> Dict[str, Any]:
    """
    Normalize a filter item.
    """
    if not isinstance(item, dict):
        raise SQLValidationError(f"Invalid filter specification: {item}")

    default_table = str(default_table).strip().upper()

    table = str(item.get("table", default_table)).strip().upper()
    column = item.get("column")
    operator = item.get("operator")
    value = item.get("value")

    if not column or not operator:
        raise SQLValidationError(f"Invalid filter specification: {item}")

    return {
        "table": table,
        "column": column,
        "operator": operator,
        "value": value,
    }


def _normalize_sort_item(item: Any, default_table: str) -> Dict[str, str]:
    """
    Normalize order_by item.
    """
    if not isinstance(item, dict):
        raise SQLValidationError(f"Invalid order_by specification: {item}")

    default_table = str(default_table).strip().upper()

    table = str(item.get("table", default_table)).strip().upper()
    column = item.get("column")
    direction = str(item.get("direction", "desc")).upper()

    if not column:
        raise SQLValidationError(f"Invalid order_by specification: {item}")

    if direction not in {"ASC", "DESC"}:
        direction = "DESC"

    return {
        "table": table,
        "column": column,
        "direction": direction,
    }


def _normalize_group_item(item: Any, default_table: str) -> Dict[str, str]:
    """
    Normalize group_by item.
    """
    return _normalize_column_item(item, default_table)


# -----------------------------------------------------------------------------
# Column expressions
# -----------------------------------------------------------------------------
def _column_sql(table: str, column: str, aliases: Optional[Dict[str, str]] = None) -> str:
    """
    Return SQL expression for a column, optionally prefixed by a table alias.
    """
    table = str(table).strip().upper()
    validate_column(table, column)
    if aliases and table in aliases:
        return f"{aliases[table]}.{quote_ident(column)}"
    return quote_ident(column)


# -----------------------------------------------------------------------------
# Filters
# -----------------------------------------------------------------------------
def _filter_sql(
    table: str,
    column: str,
    operator: str,
    value: Any,
    aliases: Optional[Dict[str, str]] = None,
) -> str:
    """
    Build SQL for a single filter.
    """
    table = str(table).strip().upper()

    if operator not in ALLOWED_OPERATORS:
        raise SQLValidationError(f"Unauthorized operator: {operator}")

    col_expr = _column_sql(table, column, aliases=aliases)

    if operator == "equals":
        return f"{col_expr} = {quote_literal(value)}"

    if operator == "not_equals":
        return f"{col_expr} <> {quote_literal(value)}"

    if operator == "contains":
        # Escape SQL single-quotes, backslash, and LIKE wildcards (% and _)
        escaped = (
            str(value)
            .replace("'", "''")
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        return f"LOWER(CAST({col_expr} AS TEXT)) LIKE LOWER('%{escaped}%') ESCAPE '\\'"

    if operator == "in":
        if not isinstance(value, list) or not value:
            raise SQLValidationError("IN operator requires a non-empty list.")
        joined = ", ".join(quote_literal(v) for v in value)
        return f"{col_expr} IN ({joined})"

    if operator == "gte":
        return f"{col_expr} >= {quote_literal(value)}"

    if operator == "gt":
        return f"{col_expr} > {quote_literal(value)}"

    if operator == "lte":
        return f"{col_expr} <= {quote_literal(value)}"

    if operator == "lt":
        return f"{col_expr} < {quote_literal(value)}"

    if operator == "between":
        if not isinstance(value, list) or len(value) != 2:
            raise SQLValidationError("between operator requires a 2-item list.")
        return f"{col_expr} BETWEEN {quote_literal(value[0])} AND {quote_literal(value[1])}"

    if operator == "between_years":
        if not isinstance(value, list) or len(value) != 2:
            raise SQLValidationError("between_years requires a 2-item list.")
        if not is_date_column(table, column):
            raise SQLValidationError(f"between_years can only be used on date columns: {table}.{column}")
        try:
            year_from = int(float(value[0]))
            year_to = int(float(value[1]))
        except Exception:
            raise SQLValidationError(f"between_years values must be numeric years, got: {value}")
        return f"EXTRACT(YEAR FROM {col_expr}) BETWEEN {year_from} AND {year_to}"

    if operator in {"last_n_days", "last_n_months", "last_n_years"}:
        if not is_date_column(table, column):
            raise SQLValidationError(f"{operator} can only be used on date columns: {table}.{column}")
        try:
            amount = max(1, int(value))
        except Exception:
            amount = 1
        unit = {
            "last_n_days": "days",
            "last_n_months": "months",
            "last_n_years": "years",
        }[operator]
        return f"{col_expr} >= CURRENT_DATE - INTERVAL '{amount} {unit}'"

    if operator == "is_null":
        return f"{col_expr} IS NULL"

    if operator == "not_null":
        return f"{col_expr} IS NOT NULL"

    raise SQLValidationError(f"Unhandled operator: {operator}")


def _where_clause(intent: Dict[str, Any], tables: List[str], aliases: Optional[Dict[str, str]] = None) -> str:
    """
    Build SQL WHERE clause from filters.
    """
    tables = [str(t).strip().upper() for t in tables]
    clauses: List[str] = []
    default_table = tables[0]

    def render_filter(raw_filter: Dict[str, Any]) -> Optional[str]:
        f = _normalize_filter_item(raw_filter, default_table=default_table)
        table = str(f["table"]).strip().upper()
        if table not in tables:
            return None
        return _filter_sql(
            table=table,
            column=f["column"],
            operator=f["operator"],
            value=f["value"],
            aliases=aliases,
        )

    def render_group(group: Dict[str, Any]) -> Optional[str]:
        if not isinstance(group, dict):
            return None

        logic = str(group.get("logic", "AND")).upper()
        if logic not in {"AND", "OR"}:
            raise SQLValidationError(f"Unauthorized filter group logic: {logic}")

        parts: List[str] = []

        for item in group.get("filters", []):
            rendered = render_filter(item)
            if rendered:
                parts.append(rendered)

        for child in group.get("groups", []):
            rendered = render_group(child)
            if rendered:
                parts.append(rendered)

        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        return "(" + f" {logic} ".join(parts) + ")"

    for raw_filter in intent.get("filters", []):
        rendered = render_filter(raw_filter)
        if rendered:
            clauses.append(rendered)

    for raw_group in intent.get("filter_groups", []):
        rendered = render_group(raw_group)
        if rendered:
            clauses.append(rendered)

    return " AND ".join(clauses) if clauses else "1=1"


# -----------------------------------------------------------------------------
# SELECT / ORDER / GROUP expressions
# -----------------------------------------------------------------------------
def _select_columns(
    intent: Dict[str, Any],
    tables: List[str],
    aliases: Optional[Dict[str, str]] = None,
) -> List[str]:
    """
    Build SELECT expressions with stable aliases.
    """
    tables = [str(t).strip().upper() for t in tables]
    cols: List[str] = []
    default_table = tables[0]

    raw_columns = intent.get("columns", [])
    normalized_columns = [
        _normalize_column_item(item, default_table=default_table)
        for item in raw_columns
    ]

    for item in normalized_columns:
        table = str(item["table"]).strip().upper()
        column = item["column"]

        if table not in tables:
            continue

        expr = _column_sql(table, column, aliases=aliases)
        label = f"{table}__{column}"
        cols.append(f"{expr} AS {quote_ident(label)}")

    if not cols:
        default_table_meta = SCHEMA_REGISTRY[default_table]
        default_select = default_table_meta.get("default_select") or default_table_meta.get("main_identifiers") or []
        for column in default_select:
            validate_column(default_table, column)
            expr = _column_sql(default_table, column, aliases=aliases)
            label = f"{default_table}__{column}"
            cols.append(f"{expr} AS {quote_ident(label)}")

    return cols


def _order_clause(
    intent: Dict[str, Any],
    tables: List[str],
    aliases: Optional[Dict[str, str]] = None,
) -> str:
    """
    Build ORDER BY clause content only (without 'ORDER BY').
    """
    tables = [str(t).strip().upper() for t in tables]
    parts: List[str] = []
    default_table = tables[0]

    for raw_item in intent.get("order_by", []):
        item = _normalize_sort_item(raw_item, default_table=default_table)
        table = str(item["table"]).strip().upper()

        if table not in tables:
            continue

        expr = _column_sql(table, item["column"], aliases=aliases)
        parts.append(f"{expr} {item['direction']}")

    return ", ".join(parts)


def _group_by_clause(
    intent: Dict[str, Any],
    tables: List[str],
    aliases: Optional[Dict[str, str]] = None,
) -> List[str]:
    """
    Build GROUP BY expressions.
    """
    tables = [str(t).strip().upper() for t in tables]
    expressions: List[str] = []
    default_table = tables[0]

    for raw_item in intent.get("group_by", []):
        item = _normalize_group_item(raw_item, default_table=default_table)
        table = str(item["table"]).strip().upper()

        if table not in tables:
            continue

        expressions.append(_column_sql(table, item["column"], aliases=aliases))

    return expressions


# -----------------------------------------------------------------------------
# Single-table compilation
# -----------------------------------------------------------------------------
def compile_single_table_sql(intent: Dict[str, Any]) -> str:
    """
    Compile a safe SQL query for a single table.
    """
    tables = intent.get("tables", [])
    if not tables:
        raise SQLValidationError("No table provided.")

    table = str(tables[0]).strip().upper()
    validate_table(table)

    query_mode = intent.get("query_mode", "list")
    validate_query_mode(query_mode)

    table_ref = format_table_reference(SCHEMA_REGISTRY[table]["physical_table"])
    where_sql = _where_clause(intent, [table])
    limit = _safe_limit(intent.get("limit", DEFAULT_LIMIT))
    order_sql = _order_clause(intent, [table])

    if query_mode == "list":
        select_cols = ", ".join(_select_columns(intent, [table]))
        sql = f"SELECT {select_cols} FROM {table_ref} WHERE {where_sql}"
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += f" LIMIT {limit}"
        return sql

    if query_mode == "count":
        return f"SELECT COUNT(*) AS row_count FROM {table_ref} WHERE {where_sql}"

    if query_mode == "count_distinct":
        raw_cols = intent.get("columns", [])
        if raw_cols:
            target_spec = _normalize_column_item(raw_cols[0], default_table=table)
            target = target_spec["column"]
        else:
            default_ids = SCHEMA_REGISTRY[table].get("main_identifiers") or []
            available = default_ids or get_columns(table)
            if not available:
                raise SQLValidationError(
                    f"No columns available for COUNT DISTINCT on table {table}. "
                    "Check the schema_registry configuration."
                )
            target = available[0]

        validate_column(table, target)
        return (
            f"SELECT COUNT(DISTINCT {quote_ident(target)}) AS distinct_count "
            f"FROM {table_ref} WHERE {where_sql}"
        )

    if query_mode == "exists":
        return (
            f"SELECT EXISTS (SELECT 1 FROM {table_ref} WHERE {where_sql}) AS exists_flag"
        )

    if query_mode == "aggregate":
        agg = intent.get("aggregation") or {}
        func = str(agg.get("function", "")).lower()

        if func not in ALLOWED_AGGREGATIONS and func != "count":
            raise SQLValidationError(f"Unauthorized aggregation function: {func}")

        column = agg.get("column")
        if not column:
            raise SQLValidationError("aggregate mode requires aggregation.column")
        validate_column(table, column)

        if func != "count" and not is_numeric_column(table, column):
            raise SQLValidationError(
                f"Aggregation {func} requires a numeric column: {table}.{column}"
            )

        if func == "count":
            return (
                f"SELECT COUNT({quote_ident(column)}) AS aggregated_value "
                f"FROM {table_ref} WHERE {where_sql}"
            )

        return (
            f"SELECT {func.upper()}({quote_ident(column)}) AS aggregated_value "
            f"FROM {table_ref} WHERE {where_sql}"
        )

    if query_mode == "distinct_values":
        raw_cols = intent.get("columns", [])
        if not raw_cols:
            raise SQLValidationError("distinct_values requires a target column.")
        target_spec = _normalize_column_item(raw_cols[0], default_table=table)
        target = target_spec["column"]
        validate_column(table, target)

        sql = (
            f"SELECT DISTINCT {quote_ident(target)} AS distinct_value "
            f"FROM {table_ref} WHERE {where_sql}"
        )
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += f" LIMIT {limit}"
        return sql

    if query_mode == "latest_record":
        select_cols = ", ".join(_select_columns(intent, [table]))
        sql = f"SELECT {select_cols} FROM {table_ref} WHERE {where_sql}"
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += " LIMIT 1"
        return sql

    if query_mode in {"top_n", "group_by"}:
        return compile_join_sql({
            "strategy": "single_table_grouped",
            "tables": [table],
            "join_path": [],
            "intent": intent,
        })

    raise SQLValidationError(f"Unhandled query mode: {query_mode}")


# -----------------------------------------------------------------------------
# Join compilation helpers
# -----------------------------------------------------------------------------
def _from_and_joins(
    tables: List[str],
    join_path: List[Dict[str, str]],
    aliases: Dict[str, str],
) -> str:
    """
    Build FROM ... LEFT JOIN ... clause.
    """
    tables = [str(t).strip().upper() for t in tables]

    if not tables:
        raise SQLValidationError("No tables supplied for join.")

    first = tables[0]
    validate_table(first)

    sql = f"{format_table_reference(SCHEMA_REGISTRY[first]['physical_table'])} {aliases[first]}"
    joined = {first}

    for edge in join_path:
        lt = str(edge["left_table"]).strip().upper()
        rt = str(edge["right_table"]).strip().upper()

        validate_table(lt)
        validate_table(rt)
        validate_column(lt, edge["left_column"])
        validate_column(rt, edge["right_column"])

        if lt in joined and rt not in joined:
            sql += (
                f" LEFT JOIN {format_table_reference(SCHEMA_REGISTRY[rt]['physical_table'])} {aliases[rt]}"
                f" ON {aliases[lt]}.{quote_ident(edge['left_column'])}"
                f" = {aliases[rt]}.{quote_ident(edge['right_column'])}"
            )
            joined.add(rt)
        elif rt in joined and lt not in joined:
            sql += (
                f" LEFT JOIN {format_table_reference(SCHEMA_REGISTRY[lt]['physical_table'])} {aliases[lt]}"
                f" ON {aliases[rt]}.{quote_ident(edge['right_column'])}"
                f" = {aliases[lt]}.{quote_ident(edge['left_column'])}"
            )
            joined.add(lt)

    missing = set(tables) - joined
    if missing:
        raise SQLValidationError(
            f"Join path did not connect all requested tables: {sorted(missing)}"
        )

    return sql


# -----------------------------------------------------------------------------
# Join / multi-table compilation
# -----------------------------------------------------------------------------
def compile_join_sql(plan: Dict[str, Any]) -> str:
    """
    Compile a SQL query using joins.
    """
    intent = plan["intent"]
    tables = plan.get("tables", [])
    tables = [str(t).strip().upper() for t in tables]
    join_path = plan.get("join_path", [])

    if not tables:
        raise SQLValidationError("No tables provided for join compilation.")

    for table in tables:
        validate_table(table)

    query_mode = intent.get("query_mode", "list")
    validate_query_mode(query_mode)

    aliases = _alias_map(tables)
    from_sql = _from_and_joins(tables, join_path, aliases)
    where_sql = _where_clause(intent, tables, aliases=aliases)
    limit = _safe_limit(intent.get("limit", DEFAULT_LIMIT))
    order_sql = _order_clause(intent, tables, aliases=aliases)

    if query_mode in {"list", "latest_record"}:
        select_cols = ", ".join(_select_columns(intent, tables, aliases=aliases))
        sql = f"SELECT {select_cols} FROM {from_sql} WHERE {where_sql}"
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += " LIMIT 1" if query_mode == "latest_record" else f" LIMIT {limit}"
        return sql

    if query_mode == "count":
        return f"SELECT COUNT(*) AS row_count FROM {from_sql} WHERE {where_sql}"

    if query_mode == "count_distinct":
        raw_cols = intent.get("columns", [])
        if not raw_cols:
            raise SQLValidationError("count_distinct requires a target column.")
        target = _normalize_column_item(raw_cols[0], default_table=tables[0])
        expr = _column_sql(target["table"], target["column"], aliases=aliases)
        return f"SELECT COUNT(DISTINCT {expr}) AS distinct_count FROM {from_sql} WHERE {where_sql}"

    if query_mode == "aggregate":
        agg = intent.get("aggregation") or {}
        func = str(agg.get("function", "")).lower()

        if func not in ALLOWED_AGGREGATIONS and func != "count":
            raise SQLValidationError(f"Unauthorized aggregation function: {func}")

        agg_table = str(agg.get("table", tables[0])).strip().upper()
        agg_column = agg.get("column")
        if not agg_column:
            raise SQLValidationError("aggregate mode requires aggregation.column")

        validate_column(agg_table, agg_column)

        if func != "count" and not is_numeric_column(agg_table, agg_column):
            raise SQLValidationError(
                f"Aggregation {func} requires a numeric column: {agg_table}.{agg_column}"
            )

        expr = _column_sql(agg_table, agg_column, aliases=aliases)

        if func == "count":
            return f"SELECT COUNT({expr}) AS aggregated_value FROM {from_sql} WHERE {where_sql}"

        return f"SELECT {func.upper()}({expr}) AS aggregated_value FROM {from_sql} WHERE {where_sql}"

    if query_mode == "exists":
        return f"SELECT EXISTS (SELECT 1 FROM {from_sql} WHERE {where_sql}) AS exists_flag"

    if query_mode == "distinct_values":
        raw_cols = intent.get("columns", [])
        if not raw_cols:
            raise SQLValidationError("distinct_values requires a target column.")
        target = _normalize_column_item(raw_cols[0], default_table=tables[0])
        expr = _column_sql(target["table"], target["column"], aliases=aliases)

        sql = f"SELECT DISTINCT {expr} AS distinct_value FROM {from_sql} WHERE {where_sql}"
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += f" LIMIT {limit}"
        return sql

    if query_mode == "group_by":
        group_exprs = _group_by_clause(intent, tables, aliases=aliases)
        if not group_exprs:
            raise SQLValidationError("group_by mode requires group_by fields.")

        group_labels = []
        default_table = tables[0]
        for idx, raw_item in enumerate(intent.get("group_by", [])):
            item = _normalize_group_item(raw_item, default_table=default_table)
            table = str(item["table"]).strip().upper()
            if table not in tables:
                continue
            label = f"{table}__{item['column']}"
            group_labels.append(f"{group_exprs[len(group_labels)]} AS {quote_ident(label)}")

        if len(group_labels) != len(group_exprs):
            group_labels = [
                f"{expr} AS {quote_ident(f'group_{idx + 1}')}"
                for idx, expr in enumerate(group_exprs)
            ]

        agg = intent.get("aggregation") or {
            "function": "count",
            "table": tables[0],
            "column": get_columns(tables[0])[0],
        }
        func = str(agg.get("function", "count")).lower()

        if func == "count":
            agg_sql = "COUNT(*) AS metric_value"
        else:
            if func not in ALLOWED_AGGREGATIONS:
                raise SQLValidationError(f"Unauthorized aggregation for group_by: {func}")

            agg_table = str(agg.get("table", tables[0])).strip().upper()
            agg_column = agg.get("column")
            if not agg_column:
                raise SQLValidationError("group_by aggregation requires a column")

            validate_column(agg_table, agg_column)
            if not is_numeric_column(agg_table, agg_column):
                raise SQLValidationError(
                    f"group_by aggregation {func} requires a numeric column: {agg_table}.{agg_column}"
                )

            agg_expr = _column_sql(agg_table, agg_column, aliases=aliases)
            agg_sql = f"{func.upper()}({agg_expr}) AS metric_value"

        sql = (
            f"SELECT {', '.join(group_labels)}, {agg_sql} "
            f"FROM {from_sql} WHERE {where_sql} "
            f"GROUP BY {', '.join(group_exprs)}"
        )
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        elif func == "min":
            sql += " ORDER BY metric_value ASC"
        else:
            sql += " ORDER BY metric_value DESC"
        sql += f" LIMIT {limit}"
        return sql

    if query_mode == "top_n":
        select_cols = ", ".join(_select_columns(intent, tables, aliases=aliases))
        sql = f"SELECT {select_cols} FROM {from_sql} WHERE {where_sql}"
        if order_sql:
            sql += f" ORDER BY {order_sql}"
        sql += f" LIMIT {limit}"
        return sql

    raise SQLValidationError(f"Unhandled join query mode: {query_mode}")


# -----------------------------------------------------------------------------
# Main planner compiler
# -----------------------------------------------------------------------------
def compile_sql(plan: Dict[str, Any]) -> Dict[str, str]:
    """
    Main compiler entrypoint.

    Returns:
    - {"_join_": "..."} for join SQL
    - {"MD": "...", "SO": "..."} for multi-query strategy
    - {"MD": "..."} for single-table strategy
    """
    strategy = plan.get("strategy")
    intent = plan["intent"]
    tables = [str(t).strip().upper() for t in plan.get("tables", [])]

    if strategy == "single_table":
        if not tables:
            raise SQLValidationError("single_table strategy requires one table")
        intent = dict(intent)
        intent["tables"] = tables
        return {tables[0]: compile_single_table_sql(intent)}

    if strategy == "join":
        plan = dict(plan)
        plan["tables"] = tables
        return {"_join_": compile_join_sql(plan)}

    if strategy == "multi_query":
        sql_map: Dict[str, str] = {}

        def group_for_table(group: Dict[str, Any], table: str) -> Optional[Dict[str, Any]]:
            if not isinstance(group, dict):
                return None

            kept_filters = []
            for item in group.get("filters", []):
                normalized = _normalize_filter_item(item, default_table=table)
                if normalized["table"] == table:
                    kept_filters.append(normalized)

            kept_groups = []
            for child in group.get("groups", []):
                kept_child = group_for_table(child, table)
                if kept_child:
                    kept_groups.append(kept_child)

            if not kept_filters and not kept_groups:
                return None

            logic = str(group.get("logic", "AND")).upper()
            if logic not in {"AND", "OR"}:
                logic = "AND"

            return {
                "logic": logic,
                "filters": kept_filters,
                "groups": kept_groups,
            }

        for table in tables:
            validate_table(table)

            sub_intent = dict(intent)
            sub_intent["tables"] = [table]

            # Keep only columns for that table
            raw_columns = intent.get("columns", [])
            sub_columns = []
            for item in raw_columns:
                normalized = _normalize_column_item(item, default_table=table)
                if normalized["table"] == table:
                    sub_columns.append(normalized)

            if not sub_columns:
                sub_columns = [{"table": table, "column": c} for c in SCHEMA_REGISTRY[table]["default_select"]]

            sub_intent["columns"] = sub_columns

            # Keep only filters for that table
            raw_filters = intent.get("filters", [])
            sub_filters = []
            for item in raw_filters:
                normalized = _normalize_filter_item(item, default_table=table)
                if normalized["table"] == table:
                    sub_filters.append(normalized)
            sub_intent["filters"] = sub_filters

            # Keep grouped filters only when they target that table
            sub_filter_groups = []
            for group in intent.get("filter_groups", []):
                kept_group = group_for_table(group, table)
                if kept_group:
                    sub_filter_groups.append(kept_group)
            sub_intent["filter_groups"] = sub_filter_groups

            # Keep only group_by for that table
            raw_groups = intent.get("group_by", [])
            sub_groups = []
            for item in raw_groups:
                normalized = _normalize_group_item(item, default_table=table)
                if normalized["table"] == table:
                    sub_groups.append(normalized)
            sub_intent["group_by"] = sub_groups

            # Keep only order_by for that table
            raw_orders = intent.get("order_by", [])
            sub_orders = []
            for item in raw_orders:
                normalized = _normalize_sort_item(item, default_table=table)
                if normalized["table"] == table:
                    sub_orders.append(normalized)
            sub_intent["order_by"] = sub_orders

            # Keep aggregation only if it targets that table
            per_table_aggregations = intent.get("per_table_aggregations") or {}
            if table in per_table_aggregations:
                sub_intent["aggregation"] = per_table_aggregations[table]

            agg = intent.get("aggregation")
            if agg and table not in per_table_aggregations:
                agg_table = str(agg.get("table", table)).strip().upper()
                if agg_table != table:
                    sub_intent["aggregation"] = None

            sql_map[table] = compile_single_table_sql(sub_intent)

        return sql_map

    raise SQLValidationError(f"Unknown planning strategy: {strategy}")
