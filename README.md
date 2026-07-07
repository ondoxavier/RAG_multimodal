# Parts & Overhaul RAG Assistant

## Objective

Hybrid RAG assistant built for the ALSTOM Parts & Overhaul service.
Deployed as a Streamlit application inside Dataiku DSS14 Code Studio.

The assistant answers business questions in French or English using two source families:

- **Structured PostgreSQL data**: tables `MD`, `SO`, `PO`, `PIR`.
- **Knowledge Bank documents**: SharePoint exports, uploaded PDFs, Word files, CSV/Excel references, and other business documents indexed in a Dataiku Knowledge Bank.

The system combines controlled Text-to-SQL, Knowledge Bank retrieval, a SQL self-correction loop, conversation memory, and LLM answer generation.
  
---

## Runtime Target

| Component | Version |
|-----------|---------|
| Dataiku DSS | 14 (Code Studio) |
| Python | 3.9+ |
| Streamlit | 1.50.0 |
| LLM (primary) | `openai:Citizen_Dev_gpt4o:gpt-4.1` |
| LLM (fallback) | `openai:Citizen_Dev_gpt4o-mini:gpt-4o-mini` |
| Embeddings | `openai:Citizen_Dev_Embedding:text-embedding-ada-002` |

---

## Project Layout

```
rag/
├── __init__.py
├── config.py
├── router.py
├── sql_intent_builder.py
├── sql_query_planner.py
├── sql_builder.py
├── sql_executor.py
├── schema_registry.py
├── orchestrator.py
├── kb_retriever.py
├── loaders.py
├── answer_generator.py
├── memory_store.py
├── excel_exporter.py
├── exports.py
├── text_utils.py
├── styles.py
├── embedding_files_upload.py   ← backward-compat wrapper
├── ui.py
├── assets/
│   ├── schema_registry.xlsx    ← mandatory business schema
│   ├── user_manual.md
│   └── sql_question_examples.md
└── tests/
    ├── test_sql_core.py        ← 34 deterministic SQL tests
    └── test_loaders.py         ← 2 tabular upload tests
```

Minimal Streamlit entry point `app.py`:

```python
from rag.ui import run_app
run_app()
```

---

## Dependencies

### Already present in the Dataiku DSS14 Code Studio base image

All production-critical packages are already installed in the standard
DSS14 Code Studio environment:

| Package | Used for |
|---------|---------|
| `langchain==0.3.27` | LLM chains and prompt templates |
| `langchain-community==0.3.27` | Document loaders (PDF, HTML, TXT) |
| `langchain-core==0.3.80` | Core abstractions |
| `openai==2.14.0` | OpenAI API calls through Dataiku |
| `pandas==2.3.3` | DataFrames, CSV/Excel parsing |
| `openpyxl==3.1.5` | Excel `.xlsx` read/write |
| `pypdf==3.17.4` | PDF parsing |
| `python-docx==0.8.11` | Word `.docx` parsing |
| `python-pptx==0.6.21` | PowerPoint `.pptx` parsing |
| `beautifulsoup4==4.14.3` | HTML parsing |
| `lxml==6.0.2` | HTML/XML parser backend |
| `streamlit==1.50.0` | Web interface |
| `psycopg2-binary==2.9.11` | PostgreSQL driver |

### The only missing package (optional)

```bash
pip install xlrd
```

Required only for legacy Excel `.xls` files (pre-2007 format). Modern `.xlsx` files work without it.

> The `unstructured` package is **not required**. Word, PowerPoint, and HTML uploads use `python-docx`, `python-pptx`, and `BSHTMLLoader` (via `beautifulsoup4`) directly — all already available in the DSS environment.

### Local development only

```bash
pip install -r requirements-dev.txt
```

---

## Features

### Routing

- Automatic route selection: **SQL**, **Knowledge Bank**, **Hybrid**, or **Blocked**.
- LLM-assisted routing with deterministic heuristic fallback.
- Destructive operations (DELETE, DROP, UPDATE, INSERT…) blocked before any SQL planning.
- Export intent detection separate from route logic: `"export the procedure PDF"` routes to documents, not SQL.

### Text-to-SQL

- Deterministic intent extraction — the LLM never writes raw SQL.
- Every table, column, filter, operator, aggregation, join, and limit is validated against `assets/schema_registry.xlsx`.
- Supported query modes: `list`, `count`, `count_distinct`, `exists`, `distinct_values`, `latest_record`, `aggregate`, `group_by`, `top_n`.
- Supported strategies: `single_table`, `join`, `multi_query`.

### SQL Self-Correction Loop

When a SQL query fails at PostgreSQL runtime, the orchestrator automatically:

1. Captures the exact PostgreSQL error message.
2. Sends the failed SQL + error + full schema + query intent to the LLM.
3. Validates the corrected SQL (must be SELECT-only, no DML/DDL keywords).
4. Re-executes the corrected query.
5. Retries up to **2 times** before returning the error to the user.

This loop is transparent to the user. If correction succeeds, the answer is delivered normally. If all retries fail, the Knowledge Bank is also searched for procedural context before returning the error.

### Business Logic

- Unit-price vs. line-amount separation: `average price` uses `poNetOrderPrice_EUR` / `soNetPrice_EUR`; `total amount` uses `poLineItem_EUR` / `soLineItem_EUR`.
- Distinct actor counts: `"How many suppliers?"` → `COUNT(DISTINCT poSupplierName1)`, never `COUNT(*)`.
- UNSPSC analytics: `MD` joins to `PO` or `SO` through `MasterCode_cleaned`; date filters applied to the transaction table, not to MD harmonization dates.
- Purchase-vs-sales comparisons: independent per-table aggregates (no distorted join averages).
- Top N: `"5 meilleurs fournisseurs par montant achat"` → `GROUP BY` + `SUM` + `LIMIT 5`.
- Minimum aggregations sort ascending; Top N / maximum sort descending.
- French and English wording fully supported.

### Filters

| Type | Example |
|------|---------|
| Exact match | `supplier "ABC Supplier"` |
| OR group | `country France or Germany` |
| AND group | `supplier "ABC" and country "France"` |
| Numeric comparison | `price > 100`, `amount at least 1000` |
| Year range | `between 2022 and 2024` |
| Relative period | `last 6 months`, `last 2 years` |
| Part filter | `for part ABC123` |
| UNSPSC filter | `UNSPSC 25174400` |
| Null checks | `is_null`, `not_null` |

LIKE wildcards (`%`, `_`) in `contains` filters are properly escaped — no SQL injection possible.

### Document Upload and Indexing

Supported formats and parsers:

| Format | Parser | Notes |
|--------|--------|-------|
| `.csv` | `pandas` | Auto-encoding (utf-8-sig → utf-8 → latin1), auto-separator |
| `.xlsx` | `openpyxl` | All sheets, per-sheet error isolation |
| `.xls` | `xlrd` | Requires `pip install xlrd` |
| `.pdf` | `pypdf` via `PyPDFLoader` | |
| `.docx` / `.doc` | `python-docx` | Paragraphs + table cells |
| `.pptx` / `.ppt` | `python-pptx` | Per-slide text + speaker notes |
| `.html` / `.htm` | `BSHTMLLoader` + `beautifulsoup4` | |
| `.txt` / `.md` | `TextLoader` | |

Upload flow:
1. Validate extension and file size (max 50 MB).
2. Save raw file to DSS managed folder (non-blocking — indexing continues even if raw save fails).
3. Parse file content with the appropriate loader.
4. Clean extracted text.
5. Split into 900-character chunks with 120-character overlap.
6. Index chunks into the Dataiku Knowledge Bank with full metadata.

Tabular upload limits:
- `UPLOAD_TABULAR_CHUNK_ROWS = 50` rows per indexed chunk
- `UPLOAD_TABULAR_MAX_ROWS_PER_SHEET = 5000` rows per sheet

### Conversation Memory

- Full conversation stored in Streamlit `session_state`.
- Character budget truncation for long conversations.
- Follow-up questions automatically rewritten into standalone questions.
- Memory persisted per conversation and restored on chat switch.

### Visualizations (SQL results)

- Scalar KPI cards for counts, distinct counts, aggregates, and existence results.
- Result profile: rows, columns, numeric fields, dimensions.
- Top 20 bar charts for grouped metrics.
- Monthly trend line charts when date and metric columns exist.
- Numeric summaries with min, max, mean, median.
- Top values table below the chart.

### Excel Export

SQL result exports contain exactly two sheets:
- `question`: original question, export timestamp, SQL strategy, tables, query mode, limit, executed SQL.
- `result`: the full SQL result table.

List exports expand up to `EXPORT_SQL_MAX_ROWS`. Top N exports keep the requested Top N limit.

---

## Schema Registry

The file `assets/schema_registry.xlsx` is **mandatory**.

Required sheets:

| Sheet | Content |
|-------|---------|
| `Tables` | Table aliases, physical names, Dataiku dataset names, descriptions |
| `MD` | Master Data columns (row 1: title, row 2: headers, row 3+: definitions) |
| `SO` | Sales Orders columns |
| `PO` | Purchase Orders columns |
| `PIR` | Price Information Records columns |
| `Joins` | Controlled join definitions between tables |
| `Table_Keywords` | Keywords used for table inference from natural language |
| `Instructions` | Optional LLM refinement instructions per table |

---

## Security

- Destructive operations blocked by pattern matching before any LLM call.
- SQL compiled from a validated intent — the LLM never writes raw SQL.
- All tables, columns, filters, operators, aggregations, and joins validated against the registry.
- SQL limits enforced: `DEFAULT_LIMIT = 200`, `MAX_LIMIT = 20000`, `EXPORT_SQL_MAX_ROWS = 20000`.
- LIKE filter values escaped for `%`, `_`, `\` to prevent wildcard injection.
- Upload validation: extension whitelist, 50 MB size limit, empty file detection.
- Read-only: only SELECT statements generated, enforced both at intent level and in the SQL compiler.

---

## Local Development

```bash
pip install -r requirements-dev.txt
pytest
```

**36 tests** covering:
- Routing safety (forbidden patterns, document/SQL/hybrid routing)
- SQL intent generation (15+ query shapes)
- SQL compilation (filters, aggregations, joins, TOP N)
- Business metric selection (unit price vs. line amount)
- Distinct counts for suppliers, customers, UNSPSC, manufacturers
- Controlled UNSPSC joins (MD → PO, MD → SO)
- Purchase-vs-sales multi-query comparison
- Complex filters (AND, OR, numeric, date, relative period)
- Export limit behavior (list vs. Top N)
- SQL Excel export sheet structure
- CSV and XLSX upload parsing

Tests do not require a live Dataiku instance. SQL queries are compiled but not executed against PostgreSQL.

---

## DSS Production Checklist

Before deploying to production:

- [ ] Folder exported as Python package named `rag`
- [ ] `app.py` imports `from rag.ui import run_app`
- [ ] `KB_ID = "RR3ivrVe"` points to the correct Knowledge Bank
- [ ] `LLM_ID` values are active and accessible
- [ ] `UPLOAD_RAW_FOLDER_ID` folder exists and has write permissions
- [ ] `EMBEDDING_ID` is valid for Knowledge Bank indexing
- [ ] `prompts_bibliotheque` dataset exists (for prompt library)
- [ ] `feedbacks` dataset exists (for feedback persistence)
- [ ] All datasets in `schema_registry.xlsx` are accessible via `SQLExecutor2`
- [ ] `Joins` sheet column names match actual PostgreSQL column names
- [ ] `__pycache__/`, `.pytest_cache/`, `pytest-cache-files-*/` excluded from upload
- [ ] 5-question smoke test passed (see DEVELOPMENT.md)

---

## Conversation History Persistence

History saved by default to `rag/.conversation_history.json`.

To use a custom path (useful when the project library is read-only):

```bash
export RAG_CONVERSATION_HISTORY_FILE=/path/to/.conversation_history.json
```
