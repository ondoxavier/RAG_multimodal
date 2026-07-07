"""
Excel exporters for chat history and SQL results.
"""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List

import pandas as pd


def _safe_writer(buffer: BytesIO):
    """Create a safe Excel writer with openpyxl."""
    return pd.ExcelWriter(buffer, engine="openpyxl")


def build_chat_excel(messages: List[Dict[str, Any]], last_sources: List[Dict[str, Any]] = None) -> bytes:
    """Build an Excel file containing the chat history."""
    rows = []
    ts_export = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for i, message in enumerate(messages):
        rows.append({
            "ExportTimestamp": ts_export,
            "Index": i,
            "Role": message.get("role", ""),
            "Time": message.get("ts", ""),
            "Content": message.get("content", ""),
        })

    buffer = BytesIO()
    with _safe_writer(buffer) as writer:
        pd.DataFrame(rows if rows else [{"Info": "No chat messages"}]).to_excel(
            writer, index=False, sheet_name="chat"
        )
        if last_sources:
            pd.DataFrame(last_sources).to_excel(
                writer, index=False, sheet_name="last_sources"
            )

    payload = buffer.getvalue()
    return payload if payload else b""


def _combined_result_dataframe(dataframes: Dict[str, Any]) -> pd.DataFrame:
    """Return one result table, even when the SQL plan produced several frames."""
    if not dataframes:
        return pd.DataFrame([{"Info": "No SQL dataframe available"}])

    frames = []
    for key, df in dataframes.items():
        if df is None or df.empty:
            frame = pd.DataFrame([{"Info": "No rows found"}])
        else:
            frame = df.copy()

        if len(dataframes) > 1:
            frame.insert(0, "result_source", str(key))
        frames.append(frame)

    return pd.concat(frames, ignore_index=True, sort=False)


def build_sql_results_excel(result_payload: Dict[str, Any], question: str = "") -> bytes:
    """
    Build a two-sheet SQL result Excel file:
    - question: user question and execution metadata
    - result: SQL result table
    """
    sql_map = result_payload.get("sql_map", {}) or {}
    dataframes = result_payload.get("dataframes", {}) or {}
    plan = result_payload.get("plan", {}) or {}
    intent = plan.get("intent", {}) or {}

    question_df = pd.DataFrame([{
        "question": question or intent.get("question", ""),
        "export_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "strategy": plan.get("strategy", ""),
        "tables": ", ".join(plan.get("tables", [])),
        "query_mode": intent.get("query_mode", ""),
        "limit": intent.get("limit", ""),
        "sql_targets": ", ".join(sql_map.keys()),
        "executed_sql": "\n\n".join(f"[{target}]\n{sql}" for target, sql in sql_map.items()),
    }])

    buffer = BytesIO()
    with _safe_writer(buffer) as writer:
        question_df.to_excel(writer, index=False, sheet_name="question")
        _combined_result_dataframe(dataframes).to_excel(writer, index=False, sheet_name="result")

    payload = buffer.getvalue()
    return payload if payload else b""
