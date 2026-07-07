# User Manual — Parts & Overhaul Assistant


** Pipeline d’automatisation pour la récupération de données depuis Outlook et MarkLogic, associé à un Assistant RAG Hybride pour l'Analyse des Données Structurées et Documentaires : Application au service Parts & Overhaul d'ALSTOM sur Dataiku DSS14 **


## What the Assistant Can Do

The assistant answers business questions using two types of sources:

- **Business data (PostgreSQL)** — structured facts: parts, suppliers, customers, purchase orders, sales orders, prices, dates, counts, rankings.
- **Knowledge Bank documents** — procedures, guides, policies, manuals, templates, SharePoint exports, and uploaded files.

It can also combine both sources when a question needs data and documentation at the same time.

The assistant is available in **French and English**.

---

## How to Ask Good Questions

Be specific. A good question usually includes:

- **the business object**: part, supplier, customer, order, UNSPSC, manufacturer
- **the table context** (if you know it): MD, SO, PO, PIR
- **the metric**: count, average price, total amount, latest record
- **filters**: country, supplier, customer, year, part number
- **the expected output**: list, top 10, comparison, Excel export

**Good examples:**

- How many purchase orders were created in 2024?
- Top 10 suppliers by total purchase amount.
- Show PO records for supplier `ABC Supplier` in the last 6 months.
- Count parts per UNSPSC code.
- What is the average PIR net price by manufacturer?
- Quels sont les 5 meilleurs fournisseurs par montant achat ?
- Compare purchase price versus sales price for part `ABC123`.

**Less effective examples:**

- Show me everything.
- Give me the price.
- What about this supplier?
- Analyze the data.

If the assistant does not identify the right table or metric, ask again with more context.

---

## Asking Business Data Questions (SQL)

Use these question types to query structured business data.

### Counts

- How many parts are in the master data?
- How many distinct UNSPSC codes do we have?
- How many purchase orders were created in 2024?
- How many suppliers purchased part `ABC123`?
- How many customers ordered part `ABC123`?
- Combien de fournisseurs avons-nous ?

> Supplier and customer counts always count **distinct** business actors, not transaction rows.

### Lists and lookups

- Show me the main information for part `ABC123`.
- List all parts with UNSPSC code `25174400`.
- Does part `ABC123` exist in the master data?
- Show the latest purchase records for part `ABC123`.
- List suppliers for part `ABC123`.
- Show sales orders for customer `ACME`.

### Aggregations

- What is the average purchase price by supplier?
- What is the total purchase amount by supplier?
- What is the maximum sales net price for part `ABC123`?
- What is the minimum purchase price by country?
- What is the total sales amount by customer in 2024?
- Quelle est la moyenne du prix achat par pays ?

> **Average, minimum, and maximum price** questions use unit-price fields.
> **Total amount or total value** questions use line-value fields.
> Minimum rankings sort from the lowest value upward. Top N / maximum sort from the highest downward.

### Top N rankings

- Top 10 suppliers by total purchase amount.
- Top 20 customers by total sales amount.
- Top 10 countries by average purchase price.
- Quels sont les 5 meilleurs fournisseurs par montant achat ?
- Top 10 fournisseurs par montant achat.

### Comparisons

- Compare average purchase price and average sales price for part `ABC123`.
- Compare purchase versus sales amount for part `ABC123`.
- Purchase price vs. sales price for part `ABC123`.

> The assistant runs two independent queries (one for PO, one for SO) to avoid average distortion from joined tables.

### Date filters

- Show purchase orders between 2022 and 2024.
- List PO records for supplier `ABC Supplier` in the last 12 months.
- Show sales orders for customer `ACME` in the last 6 months.
- Count PO records per customer in 2023.

### Multiple filters

- List PO records for supplier `ABC Supplier` and country `France`.
- Show PO records with price > 100 and country France.
- List PO records for supplier `ABC Supplier` or `DEF Supplier`.
- Count PO records for country France or Germany.
- Show sales orders for customer `ACME` and part `ABC123` in the last 6 months.

### UNSPSC analytics

- List all parts with UNSPSC code `25174400`.
- Which suppliers have the highest purchase amount for parts in UNSPSC `25174400`?
- Which customers bought parts that belong to UNSPSC `25174400` in 2024?
- Count parts per UNSPSC code.

> For UNSPSC activity questions, the assistant automatically joins master data (MD) to purchase orders (PO) or sales orders (SO). Date filters apply to the transaction table.

### Excel export

Ask for an export directly:

- Export the top 10 suppliers by total purchase amount to Excel.
- Download the PO records for supplier `ABC Supplier`.
- Create an Excel file with sales orders for customer `ACME` in 2024.
- Génère un fichier Excel avec les 5 meilleurs fournisseurs par montant achat.

The SQL result panel also provides an Excel download button whenever SQL data is available.

The SQL Excel export contains exactly two sheets:
- `question`: original question, export date, SQL mode, tables, limit, and executed SQL.
- `result`: the SQL result table.

---

## Asking Document Questions (Knowledge Bank)

Use document questions when you need a process, explanation, policy, or guide.

Examples:

- What is the procedure to create a new part?
- Explain the purchasing process.
- Where can I find the template for supplier review?
- What does the documentation say about data quality?
- Summarize the uploaded document.
- What are the steps to validate a new supplier?

Mention the document name if you know it.

---

## Uploading Documents

You can upload documents in the **sidebar**.

### Supported formats

| Format | Notes |
|--------|-------|
| PDF | |
| TXT, MD | Plain text |
| DOC, DOCX | Word — text and tables extracted |
| PPT, PPTX | PowerPoint — per-slide text and speaker notes |
| HTML, HTM | |
| CSV | All encodings, auto-separator detection |
| XLS, XLSX | All sheets, up to 5000 rows per sheet |

### How to upload

1. Drag and drop or browse files in the sidebar.
2. Click **Index uploaded documents**.
3. Check the **upload report** — each file shows `indexed` or an error.
4. Enable **Focus answers on recently uploaded documents** to prioritize those files.

> If the assistant does not use your uploaded file, check that the upload report shows `indexed` and that focus mode is enabled.

### Asking questions about uploaded files

- Summarize the document I just uploaded.
- What are the key actions in the uploaded file?
- Answer only using the uploaded procedure.
- Which suppliers appear in the uploaded CSV?
- Find rows mentioning `ABC Supplier` in the uploaded file.
- Compare the uploaded table with the standard process.
- What are the main columns in the uploaded sheet?

For Excel or CSV files, the assistant indexes rows in groups of 50 with metadata (file name, sheet name, row range, column names). Large files are indexed up to 5000 rows per sheet.

---

## Conversation Memory

The assistant remembers the full active conversation. You can use follow-up questions:

- And for 2024?
- Compare with Germany.
- Now group it by supplier.
- Export this result.
- What about the previous part?

For best results, keep one topic per conversation. Start a new chat when switching to a different analysis.

---

## SQL Auto-Correction

If a SQL query encounters a technical error, the assistant automatically:

1. Analyzes the PostgreSQL error.
2. Corrects the SQL query.
3. Re-executes the corrected query.

This is transparent — if correction succeeds, you receive the normal answer. If the query cannot be corrected after two attempts, the assistant explains the issue and searches the Knowledge Bank for related context.

---

## Understanding Visualizations

When SQL data is available, the assistant may display:

- **KPI cards** for count, distinct count, aggregate and existence results.
- **Result profile**: rows, columns, numeric fields and dimensions.
- **Bar charts** for grouped metrics (top 20 groups).
- **Monthly trend charts** when date and metric columns exist.
- **Numeric summaries**: min, max, mean, median for each measurable column.
- **Top values table** below the chart.

Visualizations are generated from the PostgreSQL result. If the result shape is not suitable for charting, the table preview is shown instead.

---

## Understanding Sources

In the result panel, the assistant shows:

- **Route**: PostgreSQL, Knowledge Bank, Hybrid, or Blocked.
- **SQL verification**: the executed SQL query.
- **Table preview**: SQL result rows.
- **Knowledge Bank documents**: sources used for document answers.
- **Visualizations**: when SQL results can be charted.

Use these panels to validate the answer before acting on it.

---

## When the Assistant Blocks a Request

The application is **read-only**. It blocks all destructive operations:

- delete, update, insert, drop, truncate, alter

Ask for analysis, listing, counting, exporting, or explanation instead.

---

## Best Practices

- Use exact values when possible: part number, supplier name, customer name, country, year.
- Put exact names in quotes: `supplier "ABC Supplier"`, `country "France"`.
- Specify the date range: `in 2024`, `between 2022 and 2024`, `last 6 months`.
- Specify the metric explicitly: `average price`, `total amount`, `top 10`.
- For French questions, use direct business wording: `fournisseurs par montant achat`, `moyenne du prix achat par pays`.
- Use follow-ups for refinements, not for completely new topics.
- Check the SQL and sources if the answer looks surprising.
- For uploaded files, always check the upload report before asking questions.

---

## Troubleshooting

**The answer is too general or off-topic:**
- Add more filters (country, year, part number, supplier).
- Specify the table context: MD, SO, PO, or PIR.
- Ask in a new conversation.

**Uploaded files are not used:**
- Verify the upload report shows `indexed`.
- Enable the **Focus answers on recently uploaded documents** option.
- Mention the file name in the question.

**SQL results look incorrect:**
- Check the executed SQL in the source panel.
- Verify the table and filters shown.
- Ask: "Which filters did you apply?"

**The answer mentions a technical error:**
- The SQL auto-correction attempted but could not fix the query.
- Try rephrasing with more precise business terms.
- Contact the system administrator if the error persists.
