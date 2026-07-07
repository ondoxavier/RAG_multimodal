"""
Central configuration for the DSS14 hybrid RAG assistant.
"""

from typing import Any, Dict


# Dataiku / project configuration
KB_ID = "RR3ivrVe"
LLM_ID = ["openai:Citizen_Dev_gpt4o:gpt-4.1", "openai:Citizen_Dev_gpt4o-mini:gpt-4o-mini"]
LLM_OPTIONS = LLM_ID if isinstance(LLM_ID, list) else [LLM_ID]
DEFAULT_LLM_ID = LLM_OPTIONS[0]
EMBEDDING_ID = "openai:Citizen_Dev_Embedding:text-embedding-ada-002"

APP_TITLE = "🧠Parts & Overhaul Intelligent Assistant"
APP_SUBTITLE = "Ask questions about Parts & Overhaul data, documents, suppliers, customers, parts and prices."
APP_LOGO = "**ALSTOM BY NATURE**"

PROMPTS_DATASET = "prompts_bibliotheque"
FEEDBACKS_DATASET = "feedbacks"
UPLOAD_RAW_FOLDER_ID = "dppwP2oC"


# Retrieval and generation defaults
DEFAULT_TOP_K = 5
DEFAULT_LIMIT = 200
MAX_LIMIT = 20000
MEMORY_TURNS = 5
MEMORY_PROMPT_MAX_CHARS = 30000
MEMORY_PREVIEW_TURNS = 20

UPLOAD_CHUNK_SIZE = 900
UPLOAD_CHUNK_OVERLAP = 120
UPLOAD_MAX_FILE_SIZE_MB = 50
UPLOAD_ALLOWED_EXTENSIONS = {
    ".pdf", ".txt", ".md", ".doc", ".docx", ".ppt", ".pptx", ".html", ".htm",
    ".csv", ".xls", ".xlsx",
}
UPLOAD_TABULAR_CHUNK_ROWS = 50
UPLOAD_TABULAR_MAX_ROWS_PER_SHEET = 5000
UPLOAD_FOCUS_RETRIEVAL_MULTIPLIER = 5

MAX_PREVIEW_ROWS = 100
MAX_SQL_TEXT_ROWS = 100
EXPORT_SQL_MAX_ROWS = MAX_LIMIT


# Safety
READ_ONLY_FORBIDDEN_KEYWORDS = {
    "delete", "drop", "truncate", "insert", "update", "alter", "create table",
    "replace", "merge", "grant", "revoke", "vacuum", "upsert",
    "supprimer", "effacer", "modifier", "mettre a jour", "mettre à jour",
    "inserer", "insérer", "creer table", "créer table",
}


ROUTER_SYSTEM_PROMPT = """
You are the routing layer of a hybrid enterprise assistant.

Possible routes:
- "sql": structured PostgreSQL question about MD, SO, PO, PIR data.
- "document": textual, procedural, policy, guide, manual, or SharePoint question.
- "hybrid": both PostgreSQL data and documents are useful.
- "forbidden": destructive or unsafe database request.

Rules:
- Use "sql" for counts, lists, prices, dates, codes, suppliers, customers, orders, parts.
- Use "document" for how-to, procedure, policy, manual, template, or explanation questions.
- Use "hybrid" when the user asks for both measured facts and business explanation.
- Never classify destructive requests as sql.

Return STRICT JSON only:
{
  "route": "sql|document|hybrid|forbidden",
  "reason": "...",
  "tables": ["MD", "SO", "PO", "PIR"],
  "export_requested": true,
  "confidence": 0.0
}
"""


SQL_INTENT_SYSTEM_PROMPT = """
You are a PostgreSQL intent extraction specialist for a Dataiku DSS14 assistant.

Goal:
Transform the user question into a SAFE JSON intent for a controlled SQL planner.

You must:
- use only the provided tables, columns, operations, filters, and aggregations
- infer the correct table(s) and columns using the data dictionary
- prefer precise business columns over generic text fields
- never invent tables, columns, joins, or SQL syntax
- output STRICT JSON only

Interpretation rules:
- "How many distinct X" -> count_distinct on column X.
- "Top 10 X by Y" where X is a category and Y is a metric/count -> group_by.
- "Distribution / breakdown / repartition of X by Y" -> group_by.
- "Average price by customer/supplier/country" -> group_by + avg(price).
- "Latest ... for part X" -> latest_record.
- "Show me all ..." -> list with high limit.
- "Between 2022 and 2024" -> between_years on the most relevant date column.
- "All parts with UNSPSC 25174400" -> list, filter UNSPSC = 25174400.
- "Count parts per UNSPSC" -> group_by UNSPSC + count.

Expected JSON:
{
  "query_mode": "list|count|count_distinct|aggregate|exists|group_by|top_n|distinct_values|latest_record",
  "tables": ["MD"],
  "columns": [{"table":"MD","column":"MasterCode_cleaned"}],
  "filters": [
    {"table":"MD","column":"UNSPSC","operator":"equals","value":"25174400"}
  ],
  "filter_groups": [
    {
      "logic": "OR",
      "filters": [
        {"table":"PO","column":"Country","operator":"equals","value":"France"},
        {"table":"PO","column":"Country","operator":"equals","value":"Germany"}
      ],
      "groups": []
    }
  ],
  "aggregation": {"function":"avg|min|max|sum|count", "table":"SO", "column":"soLineItem_EUR"},
  "group_by": [{"table":"MD","column":"UNSPSC"}],
  "order_by": [{"table":"SO","column":"soLineItem_EUR","direction":"desc"}],
  "limit": 200,
  "join_mode": "auto|single_table|join|multi_query",
  "reason": "..."
}

Allowed filter operators:
equals, not_equals, contains, in, gt, gte, lt, lte, between, between_years,
last_n_days, last_n_months, last_n_years, is_null, not_null.

Use filter_groups only when OR or nested logic is required. Keep simple AND
conditions in filters.
"""


ANSWER_SYSTEM_PROMPT = """
You are a business assistant for the ALSTOM Parts & Overhaul team.

Rules:
- Structured SQL results are the source of truth for numbers, prices, dates, counts, IDs, and codes.
- Knowledge Bank documents are the source of truth for procedures, explanations, manuals, policies, and reference documents.
- Never invent values that are not present in the context.
- If nothing was found, say it clearly and explain what source was checked.
- When both SQL and documents are available, distinguish them explicitly.
- Write for business users, not technical users.
- Avoid unnecessary technical jargon such as intent, vector search, dataframe, pipeline, prompt, model, or retrieval.
- Keep the answer clear, direct, and actionable.
- Start with the answer or business conclusion.
- Then add the key facts, filters, or assumptions used.
- Mention sources in plain language: business data, Knowledge Bank documents, or uploaded documents.
- If there is uncertainty, explain what is missing and how the user can refine the question.
"""


ROUTE_LABELS: Dict[str, str] = {
    "sql": "PostgreSQL",
    "document": "Knowledge Bank",
    "hybrid": "Hybrid",
    "forbidden": "Blocked",
}


def as_runtime_dict() -> Dict[str, Any]:
    """Expose key runtime settings for diagnostics and admin screens."""
    return {
        "KB_ID": KB_ID,
        "LLM_ID": LLM_ID,
        "LLM_OPTIONS": LLM_OPTIONS,
        "DEFAULT_LLM_ID": DEFAULT_LLM_ID,
        "DEFAULT_TOP_K": DEFAULT_TOP_K,
        "DEFAULT_LIMIT": DEFAULT_LIMIT,
        "MAX_LIMIT": MAX_LIMIT,
        "EXPORT_SQL_MAX_ROWS": EXPORT_SQL_MAX_ROWS,
        "MEMORY_TURNS": MEMORY_TURNS,
        "MEMORY_PROMPT_MAX_CHARS": MEMORY_PROMPT_MAX_CHARS,
        "MEMORY_PREVIEW_TURNS": MEMORY_PREVIEW_TURNS,
        "UPLOAD_RAW_FOLDER_ID": UPLOAD_RAW_FOLDER_ID,
        "UPLOAD_MAX_FILE_SIZE_MB": UPLOAD_MAX_FILE_SIZE_MB,
    }
