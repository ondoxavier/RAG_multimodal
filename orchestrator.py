"""
Main orchestrator for the hybrid RAG assistant.

It coordinates routing, controlled SQL, Knowledge Bank retrieval, answer
generation, memory updates, and Excel export preparation.

SQL self-correction loop
------------------------
When a SQL query returns a PostgreSQL runtime error, the orchestrator sends
the failed SQL + error to the LLM and asks for a corrected SELECT statement.
The corrected query is validated (SELECT-only, columns in schema) and
re-executed.  Up to _MAX_SQL_CORRECTION_ATTEMPTS = 2 retries are performed
before giving up and returning the error to the user.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

try:
    from langchain.docstore.document import Document
except Exception:
    from langchain_core.documents import Document

from .answer_generator import generate_answer
from .excel_exporter import build_sql_results_excel
from .kb_retriever import get_llm, search_documents
from .memory_store import add_turn, get_memory, memory_as_prompt_block
from .router import route_question
from .schema_registry import full_schema_prompt
from .sql_builder import SQLValidationError, compile_sql
from .sql_executor import SQLExecutorService
from .sql_intent_builder import apply_export_limit, build_sql_intent
from .sql_query_planner import plan_query

_MAX_SQL_CORRECTION_ATTEMPTS = 2

# DML / DDL keywords that must never appear in a corrected query
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(DELETE|DROP|TRUNCATE|INSERT|UPDATE|ALTER|CREATE|REPLACE|MERGE|GRANT|REVOKE|VACUUM)\b",
    re.IGNORECASE,
)


def _empty_sql_result() -> Dict[str, Any]:
    """Return the normalized empty SQL payload shape used by the UI."""
    return {"dataframes": {}, "documents": [], "sql_map": {}, "plan": {}}


def _sql_error_result(message: str, error_type: str) -> Dict[str, Any]:
    """Wrap SQL preparation/runtime errors as document-like context."""
    return {
        "dataframes": {},
        "documents": [
            Document(
                page_content=message,
                metadata={"source": "PostgreSQL", "type": error_type},
            )
        ],
        "sql_map": {},
        "plan": {},
        "errors": [message],
    }


def _extract_error_from_result(result: Dict[str, Any]) -> Optional[str]:
    """
    Extract the first error message from any SQL result shape.

    Handles both:
    - _sql_error_result payloads  (have an "errors" list key)
    - safe_execute payloads       (errors are embedded in document metadata)
    """
    # From _sql_error_result
    errors = result.get("errors")
    if errors:
        return str(errors[0])

    # From SQLExecutorService.safe_execute — error stored in document page_content
    if not result.get("dataframes"):
        for doc in result.get("documents", []):
            doc_type = getattr(doc, "metadata", {}).get("type", "")
            if doc_type in {"sql_runtime_error", "sql_validation_error"}:
                return str(getattr(doc, "page_content", ""))

    return None


class RAGOrchestrator:
    """Coordinates the full question-answering pipeline."""

    def __init__(self):
        """Create reusable service objects for one Streamlit session."""
        self.sql_executor = SQLExecutorService()

    # -------------------------------------------------------------------------
    # Follow-up rewriting
    # -------------------------------------------------------------------------
    def _resolve_question(self, question: str, llm) -> str:
        """
        Rewrite follow-up questions into standalone questions using the full
        active conversation memory. The original wording is kept if rewriting
        fails or if there is no previous memory.
        """
        if not get_memory():
            return question

        prompt = f"""
You rewrite follow-up user questions into standalone enterprise analytics questions.

Use the conversation memory to resolve references such as:
- "same filter", "previous result", "the supplier above"
- "and for 2024?", "compare with Germany", "export this"
- pronouns and implicit table/metric/date references

Rules:
- Preserve the user's language.
- Do not add facts not present in the memory or current question.
- If the current question is already standalone, return it unchanged.
- Return only the rewritten question, no JSON, no commentary.

Conversation memory:
{memory_as_prompt_block()}

Current user question:
{question}
"""
        try:
            rewritten = llm.predict(prompt)
            rewritten = str(rewritten).strip()
            if rewritten and len(rewritten) <= 2000:
                return rewritten
        except Exception:
            pass

        return question

    # -------------------------------------------------------------------------
    # SQL self-correction helpers
    # -------------------------------------------------------------------------
    def _correct_sql_with_llm(
        self,
        sql_map: Dict[str, str],
        error_message: str,
        intent: Dict[str, Any],
        plan: Dict[str, Any],
        llm,
    ) -> Optional[Dict[str, str]]:
        """
        Ask the LLM to fix a SQL query that produced a PostgreSQL runtime error.

        Only single-key sql_maps are supported (single_table or join strategy).
        Multi-query corrections are skipped because it is unclear which
        sub-query caused the failure.

        Returns a corrected sql_map, or None if no safe correction was produced.
        """
        if len(sql_map) != 1:
            return None

        table_key = next(iter(sql_map))
        original_sql = sql_map[table_key]
        relevant_tables = plan.get("tables", intent.get("tables", []))

        prompt = f"""You are a PostgreSQL SQL correction expert for a read-only analytics system.

A SQL SELECT query failed at runtime. Analyze the error and return a corrected SQL query.

## Failed SQL
{original_sql}

## PostgreSQL Error
{error_message}

## Schema (tables · columns · types)
{full_schema_prompt()}

## Query Intent
- Mode    : {intent.get('query_mode', 'list')}
- Tables  : {relevant_tables}
- Purpose : {intent.get('reason', '')}

## Rules
1. Return ONLY the corrected SQL SELECT statement — no explanation, no markdown fences.
2. Do not change the business logic; fix only the technical error.
3. Only reference tables and columns listed in the schema above.
4. The system is strictly read-only: DELETE, INSERT, UPDATE, DROP, ALTER are forbidden.
5. Keep the same LIMIT as the original query.

Corrected SQL:"""

        try:
            response = str(llm.predict(prompt)).strip()
            # Remove markdown code fences if the LLM wrapped the output
            response = re.sub(r"^```(?:sql)?\s*\n?", "", response, flags=re.IGNORECASE)
            response = re.sub(r"\n?```\s*$", "", response)
            response = response.strip()

            if not response:
                return None
            # Must be a SELECT statement
            if not re.match(r"^\s*SELECT\b", response, re.IGNORECASE):
                return None
            # No destructive operations
            if _FORBIDDEN_SQL_RE.search(response):
                return None

            return {table_key: response}

        except Exception:
            return None

    # -------------------------------------------------------------------------
    # SQL pipeline with self-correction loop
    # -------------------------------------------------------------------------
    def _run_sql_pipeline(self, question: str, route_info: Dict[str, Any], llm) -> Dict[str, Any]:
        """
        Build, plan, compile, and execute a controlled SQL query.

        If the first execution fails with a PostgreSQL runtime error and an LLM
        is available, the orchestrator attempts up to _MAX_SQL_CORRECTION_ATTEMPTS
        automatic corrections before returning the final error to the caller.
        """
        try:
            intent = build_sql_intent(question, llm=llm)
            intent = apply_export_limit(
                intent,
                export_requested=bool(route_info.get("export_requested")),
            )
            plan = plan_query(intent)
            sql_map = compile_sql(plan)

        except SQLValidationError as exc:
            return _sql_error_result(
                f"SQL validation error: {exc}",
                "sql_validation_error",
            )
        except Exception as exc:
            return _sql_error_result(
                f"SQL preparation error: {exc}",
                "sql_preparation_error",
            )

        # First execution attempt
        result = self.sql_executor.safe_execute(sql_map, plan)

        # Self-correction loop
        if llm is not None:
            for attempt in range(_MAX_SQL_CORRECTION_ATTEMPTS):
                error_msg = _extract_error_from_result(result)
                if not error_msg:
                    break  # No error — execution succeeded

                corrected_map = self._correct_sql_with_llm(
                    sql_map, error_msg, intent, plan, llm
                )
                if corrected_map is None:
                    break  # LLM could not produce a safe correction

                corrected_result = self.sql_executor.safe_execute(corrected_map, plan)

                if not _extract_error_from_result(corrected_result):
                    # Correction succeeded — attach metadata and return
                    corrected_result["corrected_sql"] = corrected_map
                    corrected_result["correction_attempts"] = attempt + 1
                    return corrected_result

                # Still failing — feed the corrected (but still broken) SQL into the
                # next iteration so the LLM can try again with the latest error.
                sql_map = corrected_map
                result = corrected_result

        return result

    # -------------------------------------------------------------------------
    # Main public entrypoint
    # -------------------------------------------------------------------------
    def run(
        self,
        question: str,
        top_k: int = 5,
        active_prompt=None,
        focus_upload_session_id: Optional[str] = None,
        llm_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute the complete assistant workflow for one user question.

        The returned payload is intentionally UI-friendly: route metadata,
        final answer text, SQL payload, Knowledge Bank documents, and optional
        Excel bytes.
        """
        llm = get_llm(llm_id=llm_id)
        resolved_question = self._resolve_question(question, llm)
        route_info = route_question(resolved_question, llm=llm)
        route_info["original_question"] = question
        route_info["resolved_question"] = resolved_question

        if route_info["route"] == "forbidden":
            answer = route_info["reason"]
            add_turn(
                user_question=question,
                assistant_answer=answer,
                route="forbidden",
                tables=[],
                sql_map={},
                resolved_question=resolved_question,
            )
            return {
                "route_info": route_info,
                "answer": answer,
                "sql_result": _empty_sql_result(),
                "kb_docs": [],
                "excel_bytes": None,
            }

        sql_result = _empty_sql_result()
        kb_docs = []

        if route_info["route"] in {"sql", "hybrid"}:
            sql_result = self._run_sql_pipeline(resolved_question, route_info, llm)
            planned_tables = (sql_result.get("plan") or {}).get("tables")
            if planned_tables:
                route_info["tables"] = planned_tables

        # Always search the Knowledge Bank for document and hybrid routes.
        # Also search when SQL produced an error: the KB may contain procedural
        # context that helps the user understand or work around the failure.
        sql_has_errors = _extract_error_from_result(sql_result) is not None
        if route_info["route"] in {"document", "hybrid"} or sql_has_errors:
            kb_docs = search_documents(
                resolved_question,
                top_k=top_k,
                focus_upload_session_id=focus_upload_session_id,
            )

        answer = generate_answer(
            question=question,
            route_info=route_info,
            sql_docs=sql_result.get("documents", []),
            kb_docs=kb_docs,
            llm=llm,
            active_prompt=active_prompt,
        )

        add_turn(
            user_question=question,
            assistant_answer=answer,
            route=route_info["route"],
            tables=route_info.get("tables", []),
            sql_map=sql_result.get("sql_map", {}),
            resolved_question=resolved_question,
        )

        excel_bytes = None
        if sql_result.get("sql_map") or sql_result.get("dataframes"):
            excel_bytes = build_sql_results_excel(sql_result, question=question)

        return {
            "route_info": route_info,
            "answer": answer,
            "sql_result": sql_result,
            "kb_docs": kb_docs,
            "excel_bytes": excel_bytes,
        }
