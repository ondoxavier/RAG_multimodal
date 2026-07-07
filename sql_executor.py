"""
SQL execution layer.

Executes controlled SQL queries through Dataiku SQLExecutor2 and returns:
- pandas dataframes
- document-like textual summaries
- executed SQL mapping
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional
import pandas as pd
try:
    from langchain.docstore.document import Document
except Exception:
    from langchain_core.documents import Document

try:
    from dataiku import SQLExecutor2
except Exception:
    SQLExecutor2 = None

from .schema_registry import SCHEMA_REGISTRY
from .sql_builder import SQLValidationError


class SQLExecutionResult(dict):
    """Thin dict subclass used to make the return type more explicit."""


class SQLExecutorService:
    """
    SQL execution service based on Dataiku SQLExecutor2.

    Responsibilities:
    - execute validated SQL
    - convert results to pandas DataFrames
    - convert results to LangChain Documents for the RAG layer
    """

    # -------------------------------------------------------------------------
    # Low-level execution
    # -------------------------------------------------------------------------
    def _get_executor(self, table_key: str) -> SQLExecutor2:
        """
        Build a SQLExecutor2 using the Dataiku dataset configured for a table alias.
        """
        if SQLExecutor2 is None:
            raise RuntimeError(
                "Dataiku SQLExecutor2 is not available. Use Dataiku DSS Code Studio for live SQL execution."
            )

        if table_key not in SCHEMA_REGISTRY:
            raise ValueError(f"Unknown table key: {table_key}")

        dataset_name = SCHEMA_REGISTRY[table_key]["dataset"]
        return SQLExecutor2(dataset=dataset_name)

    def _run_sql(self, table_key: str, sql_query: str) -> pd.DataFrame:
        """
        Execute a SQL query and return the result as a DataFrame.
        """
        executor = self._get_executor(table_key)
        return executor.query_to_df(sql_query)

    # -------------------------------------------------------------------------
    # Rendering helpers
    # -------------------------------------------------------------------------
    def _render_special_result(self, df: pd.DataFrame) -> Optional[str]:
        """
        Render compact text for special analytical result shapes.
        """
        if df.empty:
            return None

        if "row_count" in df.columns:
            return f"Count result: {df.iloc[0]['row_count']}"

        if "distinct_count" in df.columns:
            return f"Distinct count result: {df.iloc[0]['distinct_count']}"

        if "exists_flag" in df.columns:
            return f"Exists result: {df.iloc[0]['exists_flag']}"

        if "aggregated_value" in df.columns:
            return f"Aggregated value: {df.iloc[0]['aggregated_value']}"

        return None

    def _preview_rows(self, df: pd.DataFrame, max_rows: int = 30) -> List[str]:
        """
        Convert a DataFrame preview to compact row strings.
        """
        lines: List[str] = []
        for _, row in df.head(max_rows).iterrows():
            row_text = " | ".join(f"{col}={row[col]}" for col in df.columns)
            lines.append(f"- {row_text}")
        return lines

    def _df_to_document(
        self,
        source_label: str,
        table_key: str,
        df: pd.DataFrame,
        sql_query: str,
    ) -> Document:
        """
        Convert a DataFrame result into a LangChain Document.
        """
        if df.empty:
            text = (
                f"Source: PostgreSQL\n"
                f"Table: {table_key}\n"
                f"SQL:\n{sql_query}\n"
                f"No rows found."
            )
        else:
            special_text = self._render_special_result(df)

            if special_text:
                text = (
                    f"Source: PostgreSQL\n"
                    f"Table: {table_key}\n"
                    f"SQL:\n{sql_query}\n"
                    f"{special_text}"
                )
            else:
                lines = [
                    "Source: PostgreSQL",
                    f"Table: {table_key}",
                    f"SQL:\n{sql_query}",
                    f"Rows found: {len(df)}",
                    "Columns:",
                    f"- {', '.join(map(str, df.columns))}",
                    "Preview:",
                ]
                lines.extend(self._preview_rows(df, max_rows=30))
                text = "\n".join(lines)

        return Document(
            page_content=text,
            metadata={
                "source": source_label,
                "table": table_key,
                "sql": sql_query,
                "type": "sql_result",
                "row_count": int(len(df)),
            }
        )

    # -------------------------------------------------------------------------
    # Main execution logic
    # -------------------------------------------------------------------------
    def execute(self, sql_map: Dict[str, str], plan: Dict[str, Any]) -> SQLExecutionResult:
        """
        Execute a SQL mapping produced by sql_builder.compile_sql().

        Expected shapes:
        - {"MD": "..."} for single_table
        - {"_join_": "..."} for join
        - {"MD": "...", "SO": "..."} for multi_query
        """
        dataframes: Dict[str, pd.DataFrame] = {}
        documents: List[Document] = []

        if "_join_" in sql_map:
            if not plan.get("tables"):
                raise SQLValidationError("Join plan has no tables — cannot execute join query.")
            # For join SQL, use the first logical table only to get a SQLExecutor2 handle.
            first_table = plan["tables"][0]
            sql_query = sql_map["_join_"]

            df = self._run_sql(first_table, sql_query)
            dataframes["_join_"] = df
            documents.append(
                self._df_to_document(
                    source_label="PostgreSQL",
                    table_key="_join_",
                    df=df,
                    sql_query=sql_query,
                )
            )

        else:
            for table_key, sql_query in sql_map.items():
                df = self._run_sql(table_key, sql_query)
                dataframes[table_key] = df
                documents.append(
                    self._df_to_document(
                        source_label="PostgreSQL",
                        table_key=table_key,
                        df=df,
                        sql_query=sql_query,
                    )
                )

        return SQLExecutionResult({
            "dataframes": dataframes,
            "documents": documents,
            "sql_map": sql_map,
            "plan": plan,
        })

    def safe_execute(self, sql_map: Dict[str, str], plan: Dict[str, Any]) -> SQLExecutionResult:
        """
        Execute SQL safely with structured error handling.
        """
        try:
            return self.execute(sql_map, plan)

        except SQLValidationError as exc:
            doc = Document(
                page_content=f"SQL validation error: {exc}",
                metadata={
                    "source": "PostgreSQL",
                    "type": "sql_validation_error",
                },
            )
            return SQLExecutionResult({
                "dataframes": {},
                "documents": [doc],
                "sql_map": sql_map,
                "plan": plan,
            })

        except Exception as exc:
            doc = Document(
                page_content=f"PostgreSQL runtime error: {exc}",
                metadata={
                    "source": "PostgreSQL",
                    "type": "sql_runtime_error",
                },
            )
            return SQLExecutionResult({
                "dataframes": {},
                "documents": [doc],
                "sql_map": sql_map,
                "plan": plan,
            })
