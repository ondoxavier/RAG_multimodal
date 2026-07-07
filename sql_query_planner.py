"""
Deterministic SQL query planner.

It chooses one of:
- single_table
- join
- multi_query
"""

from __future__ import annotations

from typing import Any, Dict, List

from .schema_registry import find_join_path


JOIN_FRIENDLY_MODES = {
    "list",
    "group_by",
    "top_n",
    "distinct_values",
    "latest_record",
    "count",
    "count_distinct",
    "aggregate",
    "exists",
}


def _has_cross_table_logic(intent: Dict[str, Any], tables: List[str]) -> bool:
    """Return True when the intent references more than one requested table."""
    if len(tables) <= 1:
        return False

    used_tables = set()

    for section in ("columns", "filters", "group_by", "order_by"):
        for item in intent.get(section, []):
            if isinstance(item, dict) and item.get("table") in tables:
                used_tables.add(item["table"])

    def collect_group_tables(group: Dict[str, Any]) -> None:
        if not isinstance(group, dict):
            return
        for item in group.get("filters", []):
            if isinstance(item, dict) and item.get("table") in tables:
                used_tables.add(item["table"])
        for child in group.get("groups", []):
            collect_group_tables(child)

    for group in intent.get("filter_groups", []):
        collect_group_tables(group)

    aggregation = intent.get("aggregation") or {}
    if aggregation.get("table") in tables:
        used_tables.add(aggregation["table"])

    return len(used_tables) > 1


def plan_query(intent: Dict[str, Any]) -> Dict[str, Any]:
    """
    Choose the safest SQL execution strategy for a sanitized intent.

    Joins are used only when the schema registry has a path and the intent
    actually needs cross-table logic. Otherwise the planner splits work into
    independent per-table queries.
    """
    tables = [str(table).strip().upper() for table in intent.get("tables", []) if table]
    query_mode = intent.get("query_mode", "list")
    join_mode = intent.get("join_mode", "auto")

    if not tables:
        return {
            "strategy": "single_table",
            "tables": [],
            "join_path": [],
            "intent": intent,
        }

    if len(tables) == 1:
        return {
            "strategy": "single_table",
            "tables": tables,
            "join_path": [],
            "intent": {**intent, "tables": tables},
        }

    if join_mode == "single_table":
        return {
            "strategy": "single_table",
            "tables": [tables[0]],
            "join_path": [],
            "intent": {**intent, "tables": [tables[0]]},
        }

    join_path = find_join_path(tables)
    cross_table_logic = _has_cross_table_logic(intent, tables)

    if join_mode == "join" and join_path:
        return {
            "strategy": "join",
            "tables": tables,
            "join_path": join_path,
            "intent": {**intent, "tables": tables},
        }

    if join_mode == "join" and not join_path:
        return {
            "strategy": "multi_query",
            "tables": tables,
            "join_path": [],
            "intent": {**intent, "tables": tables},
        }

    if join_path and query_mode in JOIN_FRIENDLY_MODES and cross_table_logic:
        return {
            "strategy": "join",
            "tables": tables,
            "join_path": join_path,
            "intent": {**intent, "tables": tables},
        }

    return {
        "strategy": "multi_query",
        "tables": tables,
        "join_path": [],
        "intent": {**intent, "tables": tables},
    }
