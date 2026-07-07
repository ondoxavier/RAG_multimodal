"""
Question routing layer.

The router only decides which retrieval path is appropriate. It never generates
SQL directly.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from .config import ROUTER_SYSTEM_PROMPT
from .schema_registry import full_schema_prompt, get_tables, infer_tables_and_columns
from .text_utils import extract_first_json_object, normalize_text


_EXPORT_HINTS = [
    "export excel", "download excel", "generate excel", "create excel",
    "export xlsx", "download xlsx", "excel file", "fichier excel",
    "genere un excel", "genere un fichier excel", "exporte", "telecharge excel",
    "export", "download", "xlsx",
]

_DOC_HINTS = [
    "procedure", "policy", "manual", "guide", "documentation", "process",
    "how to", "sharepoint", "knowledge bank", "document", "pdf", "ppt",
    "mode operatoire", "manuel", "template", "modele", "instruction",
]

_SQL_HINTS = [
    "count", "how many", "avg", "average", "sum", "min", "max", "distinct",
    "show rows", "top", "latest", "exists", "between", "group by",
    "combien", "moyenne", "somme", "minimum", "maximum", "lignes",
    "price", "cost", "amount", "value", "prix", "cout",
    "reference", "part number", "pn", "unspsc",
    "customer", "client", "supplier", "vendor", "fournisseur",
    "sales", "purchase", "quotation", "pir", "md", "so", "po",
]

_STRONG_SQL_HINTS = [
    "count", "how many", "avg", "average", "sum", "min", "max", "distinct",
    "show rows", "top", "latest", "exists", "between", "group by",
    "combien", "moyenne", "somme", "minimum", "maximum", "lignes",
    "price", "cost", "amount", "value", "prix", "cout",
    "sales", "purchase", "quotation", "pir", "md", "so", "po",
    # "export", "download", "xlsx" removed: these words appear in document requests
    # too ("export the procedure PDF") and must not force the SQL route.
    # Export detection is handled separately by detect_export_request().
]


_FORBIDDEN_PATTERNS = [
    r"\b(delete|drop|truncate|insert|update|alter|merge|grant|revoke|upsert)\b",
    r"\bcreate\s+table\b",
    r"\breplace\s+(?:table|view|into)\b",
    r"\bvacuum\b",
    r"\banalyze\s+(?:table|verbose|vacuum)\b",
    r"\bsupprimer\b",
    # "effacer" and "modifier" removed: they appear too often in legitimate French
    # document questions (e.g. "comment modifier une PIR ?").  The SQL compiler
    # enforces read-only safety regardless of routing.
    r"\bmettre\s+a\s+jour\b",
    r"\binserer\b",
    r"\bcreer\s+table\b",
]


def _contains_any(normalized_question: str, hints: List[str]) -> bool:
    """Return True when any normalized hint appears in the normalized question."""
    return any(normalize_text(hint) in normalized_question for hint in hints)


def detect_export_request(question: str) -> bool:
    """Detect whether the user explicitly asks for a downloadable/exported file."""
    q = normalize_text(question)
    return _contains_any(q, _EXPORT_HINTS)


def is_forbidden_request(question: str) -> bool:
    """Block destructive database intents before any LLM or SQL planning step."""
    q = normalize_text(question)
    return any(re.search(pattern, q) for pattern in _FORBIDDEN_PATTERNS)


def _has_doc_signal(question: str) -> bool:
    """Detect wording that usually belongs to document retrieval."""
    return _contains_any(normalize_text(question), _DOC_HINTS)


def _has_sql_signal(question: str) -> bool:
    """Detect wording that usually belongs to structured data retrieval."""
    return _contains_any(normalize_text(question), _SQL_HINTS)


def _has_strong_sql_signal(question: str) -> bool:
    """Detect analytical SQL wording beyond a plain business entity mention."""
    return _contains_any(normalize_text(question), _STRONG_SQL_HINTS)


def _confidence_from_tables(tables: List[str], has_doc: bool, has_sql: bool) -> float:
    """Assign a lightweight confidence score for transparent routing metadata."""
    if tables and has_sql and not has_doc:
        return 0.80
    if tables and has_doc and has_sql:
        return 0.75
    if has_doc and not tables:
        return 0.65
    if has_sql:
        return 0.65
    return 0.50


def heuristic_route(question: str) -> Dict[str, Any]:
    """Route a question without an LLM using keywords and schema inference."""
    inferred = infer_tables_and_columns(question)
    tables = [table for table in inferred.keys() if table in get_tables()]

    has_doc = _has_doc_signal(question)
    has_sql_hint = _has_sql_signal(question)
    has_sql = has_sql_hint or bool(tables)
    export_requested = detect_export_request(question)

    if has_doc and _has_strong_sql_signal(question):
        route = "hybrid"
    elif has_doc:
        route = "document"
    elif has_sql:
        route = "sql"
    else:
        route = "hybrid"

    return {
        "route": route,
        "reason": "heuristic routing",
        "tables": [] if route == "document" else tables,
        "candidate_columns": inferred,
        "export_requested": export_requested,
        "confidence": _confidence_from_tables(tables, has_doc, has_sql),
    }


def llm_route(question: str, llm=None) -> Dict[str, Any]:
    """
    Route a question with an optional LLM, falling back to deterministic routing.

    The LLM only selects the retrieval path and candidate tables; it does not
    generate SQL.
    """
    if llm is None:
        return heuristic_route(question)

    inferred = infer_tables_and_columns(question)
    human_prompt = f"""
Question:
{question}

Schema summary:
{full_schema_prompt()}

Heuristic inferred tables and columns:
{inferred}

Return ONLY a JSON object with route, reason, tables, export_requested, confidence.
"""

    try:
        response = llm.predict(f"{ROUTER_SYSTEM_PROMPT}\n\n{human_prompt}")
        data = extract_first_json_object(response)
        if not data:
            return heuristic_route(question)

        route = data.get("route", "sql")
        if route not in {"sql", "document", "hybrid", "forbidden"}:
            route = "sql"

        tables = [table for table in data.get("tables", []) if table in get_tables()]
        if route == "document":
            tables = []

        try:
            confidence = float(data.get("confidence", 0.75))
        except Exception:
            confidence = 0.75

        return {
            "route": route,
            "reason": data.get("reason", "llm routing"),
            "tables": tables,
            "candidate_columns": inferred,
            "export_requested": bool(data.get("export_requested", False) or detect_export_request(question)),
            "confidence": max(0.0, min(confidence, 1.0)),
        }

    except Exception:
        return heuristic_route(question)


def route_question(question: str, llm=None) -> Dict[str, Any]:
    """Public routing entrypoint with read-only safety enforced first."""
    if is_forbidden_request(question):
        return {
            "route": "forbidden",
            "reason": "Read-only application. Destructive database operations are blocked.",
            "tables": [],
            "candidate_columns": {},
            "export_requested": False,
            "confidence": 1.0,
        }

    return llm_route(question, llm=llm)
