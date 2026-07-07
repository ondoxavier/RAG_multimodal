# Development Notes — Parts & Overhaul RAG Assistant

## Architecture Overview

```
User question
     │
     ▼
 router.py          ── LLM-assisted routing (sql / document / hybrid / forbidden)
     │
     ├──► sql_intent_builder.py    ── Deterministic + LLM-refined intent
     │         │
     │         ▼
     │    sql_query_planner.py     ── Strategy: single_table / join / multi_query
     │         │
     │         ▼
     │    sql_builder.py           ── Safe SQL compilation (registry-validated)
     │         │
     │         ▼
     │    sql_executor.py          ── Dataiku SQLExecutor2 → PostgreSQL
     │         │
     │         ▼  (on error)
     │    orchestrator.py          ── Self-correction loop (max 2 retries via LLM)
     │
     ├──► kb_retriever.py          ── Dataiku Knowledge Bank vector search
     │
     └──► answer_generator.py      ── Final LLM answer (ChatPromptTemplate)
               │
               ▼
          memory_store.py          ── Streamlit session_state memory
```

## DSS Runtime Objects

These objects are only available inside Dataiku DSS14 Code Studio:

- `dataiku.Dataset` — SQL queries and prompt/feedback dataset read/write
- `dataiku.Folder` — Raw upload file persistence
- `dataiku.KnowledgeBank` — Document indexing and vector search
- `dataiku.SQLExecutor2` — PostgreSQL query execution
- `dataiku.api_client()` — Project and KB handle
- `dataiku.langchain.dku_llm.DKUChatLLM` — LLM wrapper

All Dataiku imports are isolated inside functions so the SQL/routing core remains fully testable locally.

---

## Local Development

### Setup

```bash
pip install -r requirements-dev.txt
```

### Run tests

```bash
pytest
```

Expected result: **36 passed** (34 SQL core + 2 loader tests).

### Test coverage

| Module | Coverage |
|--------|---------|
| Routing safety | Forbidden patterns, document/SQL/hybrid heuristics |
| SQL intent | 15+ query shapes, FR/EN wording, filter detection |
| SQL compilation | Filters, aggregations, joins, Top N, distinct counts |
| Business metrics | Unit-price vs. line-amount selection |
| Distinct counts | Suppliers, customers, UNSPSC, manufacturers |
| UNSPSC joins | MD → PO (purchase), MD → SO (sales), date filter placement |
| Comparison | Independent PO + SO multi_query, `versus`/`vs`/`compare` triggers |
| Complex filters | AND, OR groups, numeric operators, relative periods, year ranges |
| Export | List limit expansion vs. Top N limit preservation |
| Excel export | Two-sheet contract (`question` + `result`) |
| Loaders | CSV encoding fallback, XLSX multi-sheet |

Tests do not execute PostgreSQL queries and do not call the Knowledge Bank or LLM.

---

## SQL Self-Correction Loop

Implemented in `orchestrator.py`.

When `safe_execute` returns a PostgreSQL runtime error:

1. `_extract_error_from_result()` detects errors from both `_sql_error_result` payloads (key `"errors"`) and `safe_execute` runtime errors (document metadata `type=sql_runtime_error`).
2. `_correct_sql_with_llm()` sends failed SQL + error + full schema + intent context to the LLM.
3. The corrected SQL is validated: must start with SELECT, no DML/DDL keywords allowed.
4. The corrected SQL is re-executed.
5. Up to `_MAX_SQL_CORRECTION_ATTEMPTS = 2` retries before returning the last error.

Only single-key `sql_map` (single_table or join) is auto-corrected. Multi-query strategies are not corrected automatically because it is unclear which sub-query caused the failure.

If all retries fail, the Knowledge Bank is also searched for context before returning the error to the user.

---

## Upload and Indexing Pipeline

### Loaders (no `unstructured` package needed)

| Format | Implementation |
|--------|---------------|
| `.csv` | `pandas.read_csv` with 3-encoding fallback and auto-separator |
| `.xlsx` | `pandas.read_excel(engine="openpyxl")` with per-sheet error isolation |
| `.xls` | `pandas.read_excel(engine=None)` — requires `pip install xlrd` |
| `.pdf` | `langchain_community.document_loaders.PyPDFLoader` (uses `pypdf`) |
| `.docx` / `.doc` | `python-docx` — paragraphs + table cells extracted |
| `.pptx` / `.ppt` | `python-pptx` — per-slide text + speaker notes |
| `.html` / `.htm` | `langchain_community.document_loaders.BSHTMLLoader` + `beautifulsoup4` |
| `.txt` / `.md` | `langchain_community.document_loaders.TextLoader` |

### Raw save non-blocking

If the DSS managed folder is temporarily unavailable, the raw file save failure is logged as a warning in the upload report and indexing continues. The file is still indexed into the Knowledge Bank.

### Error visibility

Parse failures surface the actual exception message in the upload report (e.g., `"Cannot open Excel file 'data.xlsx': File is not a zip file"`).

---

## DSS Deployment Checklist

### Before deploying a changed version

- [ ] Run `pytest` locally — all 36 tests must pass
- [ ] Verify `KB_ID`, `LLM_ID`, `UPLOAD_RAW_FOLDER_ID` in `config.py`
- [ ] Verify all datasets in `schema_registry.xlsx` are accessible
- [ ] Exclude `__pycache__/`, `.pytest_cache/`, `pytest-cache-files-*/` from the upload

### 5-question smoke test in Code Studio

Run these 5 questions after each deployment:

```
1. "How many distinct suppliers do we have?"
   Expected: SQL → COUNT(DISTINCT poSupplierName1)

2. "Top 5 suppliers by total purchase amount"
   Expected: SQL → GROUP BY poSupplierName1, SUM(poLineItem_EUR), LIMIT 5

3. "Compare average purchase price versus average sales price for part ABC123"
   Expected: SQL multi_query → independent AVG on PO and SO

4. "What is the supplier onboarding procedure?"
   Expected: route = document → Knowledge Bank results

5. Upload a small CSV or Excel file, then ask:
   "Which suppliers appear in the uploaded file?"
   Expected: upload report shows 'indexed', focus mode returns content
```

### Validation points per query type

| Query type | Check |
|------------|-------|
| Simple count | `COUNT(*)` or `COUNT(DISTINCT ...)` |
| Aggregation `average price` | Uses `poNetOrderPrice_EUR` or `soNetPrice_EUR` (unit price) |
| Aggregation `total amount` | Uses `poLineItem_EUR` or `soLineItem_EUR` (line value) |
| Top N | `ORDER BY metric_value DESC LIMIT N`, correct N |
| Minimum grouped | `ORDER BY metric_value ASC` |
| UNSPSC purchase | JOIN MD → PO through `MasterCode_cleaned` |
| UNSPSC sales | JOIN MD → SO through `MasterCode_cleaned` |
| PO vs SO comparison | Two independent queries, `strategy = multi_query` |
| Document question | Route = document, KB documents returned |
| Upload + focus | Upload report shows `indexed`, focus mode enabled |
| Excel export | Two sheets: `question` + `result` |

---

## Important Runtime Invariants

These behaviors are intentional and must not be changed without updating tests:

- **Unit price vs. line amount**: `average/min/max price` uses unit-price columns; `total amount/value` uses line-value columns. Both families exist in PO and SO.
- **Supplier/customer count**: always `COUNT(DISTINCT ...)`, never `COUNT(*)`. Guard removed from the rule so it applies even without a part filter.
- **Top N limit**: preserved in export mode (`apply_export_limit` leaves Top N untouched; only list queries are expanded).
- **UNSPSC date filter placement**: date filters in UNSPSC activity questions apply to the transaction table (PO/SO), not to the MD harmonization date `lastHarmonizedDate_cleaned`.
- **PO vs SO comparison**: uses `join_mode = multi_query` with `per_table_aggregations` — never a JOIN — to avoid average distortion from many-to-many rows.
- **CSV/Excel uploads**: indexed as text documents, not added as SQL tables. Use Knowledge Bank + focus mode to query them.
- **LIKE injection safety**: `%`, `_`, and `\` characters in `contains` filter values are escaped with `ESCAPE '\\'`.

---

## Configuration Reference

Key settings in `config.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `KB_ID` | `"RR3ivrVe"` | Dataiku Knowledge Bank ID |
| `LLM_ID` | `["openai:Citizen_Dev_gpt4o:gpt-4.1", "openai:Citizen_Dev_gpt4o-mini:gpt-4o-mini"]` | LLM options |
| `EMBEDDING_ID` | `"openai:Citizen_Dev_Embedding:text-embedding-ada-002"` | Embedding model |
| `UPLOAD_RAW_FOLDER_ID` | `"dppwP2oC"` | DSS managed folder for raw uploads |
| `DEFAULT_LIMIT` | `200` | Default SQL row limit |
| `MAX_LIMIT` | `20000` | Maximum SQL row limit |
| `EXPORT_SQL_MAX_ROWS` | `20000` | Limit for list exports |
| `MEMORY_TURNS` | `5` | Turns kept in active memory |
| `UPLOAD_MAX_FILE_SIZE_MB` | `50` | Upload size cap |
| `UPLOAD_TABULAR_CHUNK_ROWS` | `50` | Rows per indexed chunk for CSV/Excel |
| `UPLOAD_TABULAR_MAX_ROWS_PER_SHEET` | `5000` | Max rows indexed per sheet |
| `UPLOAD_CHUNK_SIZE` | `900` | Text splitter chunk size (chars) |
| `UPLOAD_CHUNK_OVERLAP` | `120` | Text splitter overlap (chars) |
| `UPLOAD_FOCUS_RETRIEVAL_MULTIPLIER` | `5` | KB retrieval multiplier in focus mode |
