# SQL Question Examples — Parts & Overhaul Assistant

Use these examples to test and validate the assistant on structured PostgreSQL data.
The expected route for all examples below is **SQL** unless marked otherwise.

---

## Level 1 — Simple Lookups

- Show me the main information for part `ABC123`.
- List all parts with UNSPSC code `25174400`.
- Does part `ABC123` exist in the master data?
- Show the latest purchase records for part `ABC123`.
- List suppliers for part `ABC123`.
- Show sales orders for customer `ACME`.
- Show the latest PIR price for part `ABC123`.

---

## Level 2 — Counts and Distinct Counts

- How many parts are in the master data?
- How many distinct UNSPSC codes do we have?
- How many UNSPSC codes do we have?
- Count parts per UNSPSC code.
- How many purchase orders were created in 2024?
- How many suppliers purchased part `ABC123`?
- How many customers ordered part `ABC123`?
- How many suppliers do we have?
- How many customers do we have?
- Combien de fournisseurs avons-nous ?
- Combien de clients avons-nous ?
- How many manufacturers are referenced in PIR?

**Expected behavior:**
- Supplier/customer/manufacturer questions count **distinct** actors (`COUNT(DISTINCT ...)`), never total rows.
- "How many UNSPSC codes?" uses `COUNT(DISTINCT UNSPSC)` even without the word "distinct".

---

## Level 3 — Aggregations

- What is the average purchase price by supplier?
- What is the total purchase amount by supplier?
- What is the maximum sales net price for part `ABC123`?
- What is the minimum purchase price by country?
- What is the average PIR net price by manufacturer?
- What is the total sales amount by customer in 2024?
- What is the purchase price min for part `ABC123`?
- Quelle est la moyenne du prix achat par pays ?
- Quelle est la somme des montants d'achat par fournisseur ?

**Expected behavior:**
- `average / min / max price` → unit-price columns (`poNetOrderPrice_EUR`, `soNetPrice_EUR`, `EINEnetPrice_EUR`).
- `total amount / total value / montant` → line-value columns (`poLineItem_EUR`, `soLineItem_EUR`).
- `minimum ... by ...` → grouped query sorted ascending (`ORDER BY metric_value ASC`).

---

## Level 4 — Top N Rankings

- Top 10 suppliers by total purchase amount.
- Top 20 customers by total sales amount.
- Top 10 parts by purchase order value.
- Top 10 countries by average purchase price.
- Top 15 manufacturers by PIR average price.
- Top 5 UNSPSC codes by number of parts.
- Show the top 5 most expensive PO records.
- Quels sont les 5 meilleurs fournisseurs par montant achat ?
- Top 10 fournisseurs par montant achat.
- Quels sont les 10 clients avec le plus grand montant de ventes ?

**Expected behavior:**
- Purchase amount rankings use PO line value (`poLineItem_EUR`), not unit price.
- Sales amount rankings use SO line value (`soLineItem_EUR`), not unit price.
- The requested Top N limit is preserved exactly — `"5 meilleurs"` → `LIMIT 5`.
- Results sorted descending (`ORDER BY metric_value DESC`).

---

## Level 5 — Date Filters

- Show purchase orders between 2022 and 2024.
- Count sales orders per customer in 2023.
- Show PIR records valid from 2024.
- List PO records for supplier `ABC Supplier` in the last 12 months.
- Show sales orders for customer `ACME` in the last 6 months.
- What is the average purchase price by supplier over the last 2 years?
- How many purchase orders were created between 2021 and 2023?

---

## Level 6 — Multiple AND Filters

- List PO records for supplier `ABC Supplier` and country `France`.
- Count parts with UNSPSC `25174400` by leading site.
- Show sales orders for customer `ACME` and part `ABC123`.
- Show PIR records for manufacturer `ABC Manufacturer` and country `Germany`.
- What is the total purchase amount for supplier `ABC Supplier` between 2023 and 2024?
- Show master data parts with quality status `Good` and lifecycle `Active`.
- Show sales orders for customer `ACME` and part `ABC123` in the last 6 months.
- Show PO records with supplier `ABC Supplier`, country `France`, and price above 100.

---

## Level 7 — OR Filters

- List PO records for supplier `ABC Supplier` or `DEF Supplier`.
- Show sales orders for customer `ACME` or `Global Rail`.
- List PIR records for manufacturer `ABC Manufacturer` or `DEF Manufacturer`.
- Count PO records for country `France` or `Germany`.
- Count PO records for country France or Germany.
- Show purchase orders for supplier `ABC Supplier` or `DEF Supplier` in the last 6 months.

---

## Level 8 — Numeric Comparison Filters

- Show PO records with price > 100.
- Show PO records with price below 50 and country France.
- Show purchase orders with amount at least 1000.
- Show sales orders with price over 500 and customer `ACME`.
- Show PIR records with price less than 25 and manufacturer `ABC Manufacturer`.
- Afficher les lignes PO avec montant supérieur à 500.
- Show PO records with amount > 100.

**Expected behavior:**
- `price > 100` or `amount > 100` → list mode with a numeric filter, **not** aggregate mode.
- `montant supérieur à X` → list filter, not aggregate.

---

## Level 9 — UNSPSC Analytics

- List all parts with UNSPSC code `25174400`.
- Count parts per UNSPSC code.
- Which suppliers have the highest purchase amount for parts in UNSPSC `25174400`?
- Which customers bought parts that belong to UNSPSC `25174400` in 2024?
- Top 10 UNSPSC codes by number of parts.
- What is the total purchase amount for UNSPSC `25174400`?

**Expected behavior:**
- `"Which suppliers ... for parts in UNSPSC X"` → JOIN MD to PO through `MasterCode_cleaned`.
- `"Which customers ... UNSPSC X in 2024"` → JOIN MD to SO; date filter applied to `soDate_cleaned`, not to MD dates.
- `"count distinct UNSPSC"` → `COUNT(DISTINCT "UNSPSC")` on MD.

---

## Level 10 — Comparisons

- Compare average purchase price and average sales price for part `ABC123`.
- Compare purchase versus sales amount for part `ABC123`.
- Purchase price vs. sales price for part `ABC123`.
- Comparer le prix d'achat et le prix de vente pour la pièce `ABC123`.
- What is the difference between purchase and sales average for part `ABC123`?

**Expected behavior:**
- Route: `strategy = multi_query` with two independent queries (one PO, one SO).
- No JOIN between PO and SO — independent aggregates to avoid average distortion.
- Triggers: `compare`, `versus`, `vs`, `difference`, `comparaison`, `comparer`.

---

## Level 11 — Export-Oriented Questions

- Export the top 10 suppliers by total purchase amount to Excel.
- Generate an Excel file with all PO records for supplier `ABC Supplier`.
- Download the list of parts with UNSPSC `25174400`.
- Export sales orders for customer `ACME` in 2024.
- Create an Excel export of PIR prices for manufacturer `ABC Manufacturer`.
- Génère un fichier Excel avec les 5 meilleurs fournisseurs par montant achat.

**Expected behavior:**
- Route: `sql`, `export_requested = True`.
- List exports: limit expanded to `EXPORT_SQL_MAX_ROWS` (20 000).
- Top N exports: limit kept at the requested N (not expanded).
- Export sheet contract: `question` + `result`.

---

## Level 12 — Follow-Up Questions (Conversation Memory)

### Scenario A: Purchase amount analysis

Initial question:
> Top 10 suppliers by total purchase amount in 2023.

Follow-ups:
- And for 2024?
- Compare with Germany only.
- Now show the same analysis by country.
- Export this result.
- Which supplier has the highest average price instead?

### Scenario B: PO records filter

Initial question:
> Show purchase orders for supplier `ABC Supplier` in the last 12 months.

Follow-ups:
- Only for France.
- What is the average price?
- Group it by part number.
- Show the top 10 parts.
- Export the result to Excel.

### Scenario C: UNSPSC drill-down

Initial question:
> Which suppliers have the highest purchase amount for parts in UNSPSC `25174400`?

Follow-ups:
- And for 2024 only?
- Show the same for sales customers.
- What is the average price for this UNSPSC?

---

## Level 13 — Routing Edge Cases

These examples validate the routing logic.

| Question | Expected route |
|----------|----------------|
| `"Analyze purchase orders by supplier"` | sql (not blocked — `ANALYZE` is a business word here) |
| `"drop table MD"` | forbidden |
| `"please update the supplier records"` | forbidden |
| `"What is the supplier onboarding procedure?"` | document |
| `"Export the procedure manual to PDF"` | document (export word does not force sql) |
| `"Export top 10 suppliers to Excel"` | sql with `export_requested = True` |
| `"How many suppliers do we have and what is the process to add a new one?"` | hybrid |

---

## Notes on Metric Interpretation

| Question wording | Metric used | Column |
|-----------------|-------------|--------|
| `average price`, `prix moyen`, `moyenne prix achat` | Unit price | `poNetOrderPrice_EUR`, `soNetPrice_EUR` |
| `total amount`, `montant total`, `montant achat`, `total purchase amount` | Line value | `poLineItem_EUR`, `soLineItem_EUR` |
| `min price`, `minimum price`, `prix minimum`, `plus bas` | Unit price min | `poNetOrderPrice_EUR` |
| `max price`, `maximum`, `plus élevé`, `highest price` | Unit price max | `poNetOrderPrice_EUR` |
| `how many suppliers`, `combien de fournisseurs` | Distinct count | `COUNT(DISTINCT poSupplierName1)` |
| `how many customers`, `combien de clients` | Distinct count | `COUNT(DISTINCT soCustomerName1)` |
| `how many UNSPSC` | Distinct count | `COUNT(DISTINCT "UNSPSC")` |
| `how many manufacturers` | Distinct count | `COUNT(DISTINCT manufacturedBy)` |
