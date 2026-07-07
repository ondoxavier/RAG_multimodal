"""Regression tests for routing, SQL intent generation, and SQL compilation."""

import pathlib
import sys
from io import BytesIO

import pandas as pd


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from rag.config import EXPORT_SQL_MAX_ROWS
from rag.excel_exporter import build_sql_results_excel
from rag.orchestrator import RAGOrchestrator
from rag.router import is_forbidden_request, route_question
from rag.sql_builder import compile_sql
from rag.sql_intent_builder import apply_export_limit, build_sql_intent
from rag.sql_query_planner import plan_query


def compile_question(question):
    """Build the deterministic SQL artifacts for one natural-language question."""
    intent = build_sql_intent(question)
    plan = plan_query(intent)
    return intent, plan, compile_sql(plan)


def test_analyze_business_question_is_not_blocked():
    """Business analysis wording must not be confused with SQL ANALYZE."""
    assert not is_forbidden_request("Analyze purchase orders by supplier")


def test_destructive_sql_request_is_blocked():
    """Destructive database operations must be rejected before SQL planning."""
    assert is_forbidden_request("drop table MD")
    assert is_forbidden_request("please update the supplier records")


def test_unspsc_distinct_count_sql():
    """Distinct UNSPSC count should compile to COUNT(DISTINCT ...) on MD."""
    intent, plan, sql_map = compile_question("How many distinct UNSPSC codes do we have?")

    assert intent["query_mode"] == "count_distinct"
    assert plan["strategy"] == "single_table"
    assert "COUNT(DISTINCT" in sql_map["MD"]
    assert '"UNSPSC"' in sql_map["MD"]


def test_top_supplier_purchase_amount_sql():
    """Top suppliers by amount should group PO data and sum the metric."""
    intent, plan, sql_map = compile_question("Top 10 suppliers by total purchase amount.")

    assert intent["query_mode"] == "group_by"
    assert intent["tables"] == ["PO"]
    assert plan["strategy"] == "single_table"
    assert "SUM(" in sql_map["PO"]
    assert '"poLineItem_EUR"' in sql_map["PO"]
    assert "ORDER BY metric_value DESC LIMIT 10" in sql_map["PO"]


def test_top_countries_by_average_purchase_price_sql():
    """Average purchase price by country should use grouped PO aggregation."""
    intent, _, sql_map = compile_question("Top 10 countries by average purchase price.")

    assert intent["query_mode"] == "group_by"
    assert intent["group_by"] == [{"table": "PO", "column": "Country"}]
    assert intent["aggregation"]["function"] == "avg"
    assert "AVG(" in sql_map["PO"]
    assert '"poNetOrderPrice_EUR"' in sql_map["PO"]
    assert 't1."Country"' in sql_map["PO"]
    assert "LIMIT 10" in sql_map["PO"]


def test_minimum_purchase_price_by_country_is_grouped_and_sorted_ascending():
    """Min/max aggregations with 'by' should produce grouped analytics."""
    intent, _, sql_map = compile_question("What is the minimum purchase price by country?")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "group_by"
    assert intent["aggregation"]["function"] == "min"
    assert intent["group_by"] == [{"table": "PO", "column": "Country"}]
    assert "MIN(" in sql
    assert "ORDER BY metric_value ASC" in sql


def test_count_distinct_suppliers_for_part():
    """Supplier count for a part should count distinct suppliers, not PO rows."""
    intent, _, sql_map = compile_question("How many suppliers purchased part ABC123?")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "count_distinct"
    assert intent["columns"] == [{"table": "PO", "column": "poSupplierName1"}]
    assert 'COUNT(DISTINCT "poSupplierName1")' in sql
    assert "ABC123" in sql


def test_count_distinct_customers_for_part():
    """Customer count for a part should count distinct customers, not SO rows."""
    intent, _, sql_map = compile_question("How many customers ordered part ABC123?")

    sql = sql_map["SO"]
    assert intent["query_mode"] == "count_distinct"
    assert intent["columns"] == [{"table": "SO", "column": "soCustomerName1"}]
    assert 'COUNT(DISTINCT "soCustomerName1")' in sql
    assert "ABC123" in sql


def test_unspsc_supplier_purchase_amount_uses_md_po_join():
    """UNSPSC purchase rankings should join MD classification to PO amounts."""
    intent, plan, sql_map = compile_question(
        "Which suppliers have the highest purchase amount for parts in UNSPSC 25174400?"
    )

    sql = sql_map["_join_"]
    assert intent["query_mode"] == "group_by"
    assert plan["strategy"] == "join"
    assert plan["tables"] == ["MD", "PO"]
    assert 't1."UNSPSC" = \'25174400\'' in sql
    assert 'SUM(t2."poLineItem_EUR")' in sql
    assert 'GROUP BY t2."poSupplierName1"' in sql


def test_unspsc_customer_sales_list_uses_md_so_join_and_so_date():
    """UNSPSC customer questions should filter classification in MD and dates in SO."""
    intent, plan, sql_map = compile_question(
        "Which customers bought parts that belong to UNSPSC 25174400 in 2024?"
    )

    sql = sql_map["_join_"]
    assert intent["query_mode"] == "distinct_values"
    assert plan["strategy"] == "join"
    assert plan["tables"] == ["MD", "SO"]
    assert 't1."UNSPSC" = \'25174400\'' in sql
    assert 'EXTRACT(YEAR FROM t2."soDate_cleaned") BETWEEN 2024 AND 2024' in sql
    assert "lastHarmonizedDate_cleaned" not in sql


def test_purchase_sales_average_comparison_uses_independent_queries():
    """Purchase/sales comparisons should avoid average distortion from joins."""
    intent, plan, sql_map = compile_question(
        "Compare average purchase price and average sales price for part ABC123."
    )

    assert intent["query_mode"] == "aggregate"
    assert plan["strategy"] == "multi_query"
    assert set(sql_map) == {"PO", "SO"}
    assert 'AVG("poNetOrderPrice_EUR")' in sql_map["PO"]
    assert 'AVG("soNetPrice_EUR")' in sql_map["SO"]
    assert "ABC123" in sql_map["PO"]
    assert "ABC123" in sql_map["SO"]


def test_french_top_suppliers_by_purchase_amount():
    """French purchase wording should prioritize PO and sum purchase line values."""
    intent, _, sql_map = compile_question("Quels sont les 5 meilleurs fournisseurs par montant achat ?")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "group_by"
    assert intent["tables"] == ["PO"]
    assert intent["limit"] == 5
    assert intent["group_by"] == [{"table": "PO", "column": "poSupplierName1"}]
    assert 'SUM(t1."poLineItem_EUR")' in sql
    assert "LIMIT 5" in sql


def test_top_parts_by_purchase_order_value_sql():
    """Top parts by purchase value should group by part reference."""
    intent, _, sql_map = compile_question("Top 10 parts by purchase order value.")

    assert intent["query_mode"] == "group_by"
    assert intent["group_by"] == [{"table": "PO", "column": "MasterCode_cleaned"}]
    assert intent["aggregation"]["function"] == "sum"
    assert "SUM(" in sql_map["PO"]
    assert 't1."MasterCode_cleaned"' in sql_map["PO"]
    assert "LIMIT 10" in sql_map["PO"]


def test_po_or_supplier_filter_sql():
    """Quoted supplier alternatives should compile as an OR filter group."""
    _, _, sql_map = compile_question(
        'List PO records for supplier "ABC Supplier" or "DEF Supplier".'
    )

    sql = sql_map["PO"]
    assert '"poSupplierName1" = \'ABC Supplier\'' in sql
    assert " OR " in sql
    assert '"poSupplierName1" = \'DEF Supplier\'' in sql


def test_multiple_explicit_filters_are_combined_with_and():
    """Distinct explicit filters should remain combined with AND."""
    intent, _, sql_map = compile_question(
        'List PO records for supplier "ABC Supplier" and country "France".'
    )

    sql = sql_map["PO"]
    assert intent["query_mode"] == "list"
    assert '"poSupplierName1" = \'ABC Supplier\'' in sql
    assert '"Country" = \'France\'' in sql
    assert " AND " in sql


def test_unquoted_country_or_filter_group():
    """Common unquoted country names should still create OR filters."""
    intent, _, sql_map = compile_question("Count PO records for country France or Germany.")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "count"
    assert intent["filter_groups"][0]["logic"] == "OR"
    assert '"Country" = \'France\'' in sql
    assert '"Country" = \'Germany\'' in sql
    assert " OR " in sql


def test_numeric_comparison_filter():
    """Metric comparisons such as price > 100 should target price columns."""
    intent, _, sql_map = compile_question("Show PO records with price > 100 and country France.")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "list"
    assert '"Country" = \'France\'' in sql
    assert '"poNetOrderPrice_EUR" > 100' in sql


def test_customer_part_and_relative_period_filters():
    """Customer, part, and relative date filters should combine cleanly."""
    _, _, sql_map = compile_question(
        'Show sales orders for customer "ACME" and part "ABC123" in the last 6 months.'
    )

    sql = sql_map["SO"]
    assert '"soCustomerName1" = \'ACME\'' in sql
    assert "LIKE LOWER('%ABC123%')" in sql
    assert "INTERVAL '6 months'" in sql
    assert "sales%')" not in sql


def test_export_request_is_detected_without_blocking():
    """Export wording should be detected without triggering forbidden routing."""
    route = route_question("Export the top 10 suppliers by total purchase amount to Excel")

    assert route["route"] == "sql"
    assert route["export_requested"] is True


def test_supplier_procedure_routes_to_documents():
    """A supplier procedure question is documentary, not a structured SQL lookup."""
    route = route_question("What is the supplier onboarding procedure?")

    assert route["route"] == "document"


def test_part_reference_does_not_use_generic_words_as_code():
    """Generic nouns around a part reference must not become the part filter."""
    intent, _, sql_map = compile_question("List suppliers for part ABC123.")

    sql = sql_map["PO"]
    assert intent["query_mode"] == "list"
    assert "ABC123" in sql
    assert "%suppliers%" not in sql.lower()


def test_recent_activity_is_not_latest_record_request():
    """'Recent activity' should not be reduced to one latest record."""
    intent = build_sql_intent("Which parts have purchase activity but no recent sales activity?")

    assert intent["query_mode"] != "latest_record"


def test_orchestrator_does_not_expand_intent_tables_from_router(monkeypatch):
    """Router candidates must not force unrelated tables into SQL compilation."""
    orchestrator = RAGOrchestrator()
    captured = {}

    def fake_safe_execute(sql_map, plan):
        captured["sql_map"] = sql_map
        captured["plan"] = plan
        return {"dataframes": {}, "documents": [], "sql_map": sql_map, "plan": plan}

    monkeypatch.setattr(orchestrator.sql_executor, "safe_execute", fake_safe_execute)

    orchestrator._run_sql_pipeline(
        "What is the average purchase price by supplier?",
        {"route": "sql", "tables": ["PO", "MD"], "export_requested": False},
        llm=None,
    )

    assert captured["plan"]["tables"] == ["PO"]
    assert list(captured["sql_map"].keys()) == ["PO"]


def test_export_expands_list_limit_to_export_cap():
    """List exports should expand up to the configured export cap."""
    intent = build_sql_intent("Export all PO records for supplier \"ABC Supplier\" to Excel")
    expanded = apply_export_limit(intent, export_requested=True)

    assert expanded["query_mode"] == "list"
    assert expanded["limit"] == EXPORT_SQL_MAX_ROWS
    assert expanded["export_expanded"] is True


def test_export_does_not_expand_top_n_limit():
    """Top-N exports should keep the requested business limit."""
    intent = build_sql_intent("Export the top 10 suppliers by total purchase amount to Excel")
    expanded = apply_export_limit(intent, export_requested=True)

    assert expanded["query_mode"] == "group_by"
    assert expanded["limit"] == 10


# ---------------------------------------------------------------------------
# New regression tests for fixes applied in this patch
# ---------------------------------------------------------------------------

def test_amount_filter_does_not_trigger_aggregate_mode():
    """'amount > X' is a list filter, NOT an aggregate request."""
    intent, _, sql_map = compile_question("Show PO records with amount > 100.")

    assert intent["query_mode"] == "list"
    assert '"poNetOrderPrice_EUR" > 100' in sql_map["PO"]


def test_montant_filter_does_not_trigger_aggregate_mode():
    """French 'montant supérieur à X' is a list filter, not an aggregate request."""
    intent, _, _ = compile_question(
        "Afficher les lignes PO avec montant superieur a 500."
    )
    assert intent["query_mode"] == "list"


def test_how_many_suppliers_counts_distinct_even_without_part():
    """'How many suppliers do we have?' must give count_distinct, not COUNT(*)."""
    intent, _, sql_map = compile_question("How many suppliers do we have?")

    assert intent["query_mode"] == "count_distinct"
    assert intent["columns"] == [{"table": "PO", "column": "poSupplierName1"}]
    assert 'COUNT(DISTINCT "poSupplierName1")' in sql_map["PO"]


def test_how_many_customers_counts_distinct_even_without_part():
    """'How many customers do we have?' must give count_distinct, not COUNT(*)."""
    intent, _, sql_map = compile_question("Combien de clients avons-nous ?")

    assert intent["query_mode"] == "count_distinct"
    assert intent["columns"] == [{"table": "SO", "column": "soCustomerName1"}]
    assert 'COUNT(DISTINCT "soCustomerName1")' in sql_map["SO"]


def test_how_many_unspsc_without_distinct_keyword():
    """'How many UNSPSC codes?' must give count_distinct even without 'distinct'."""
    intent, _, sql_map = compile_question("How many UNSPSC codes do we have?")

    assert intent["query_mode"] == "count_distinct"
    assert '"UNSPSC"' in sql_map["MD"]
    assert "COUNT(DISTINCT" in sql_map["MD"]


def test_compare_purchase_sales_with_versus_keyword():
    """'purchase versus sales' must trigger independent multi-query comparison."""
    intent, plan, sql_map = compile_question(
        "Compare purchase price versus sales price for part ABC123."
    )

    assert plan["strategy"] == "multi_query"
    assert set(sql_map) == {"PO", "SO"}
    assert "ABC123" in sql_map["PO"]
    assert "ABC123" in sql_map["SO"]


def test_min_at_end_of_sentence_is_detected():
    """'What is the min?' must detect min aggregation even without trailing space."""
    intent, _, _ = compile_question("What is the purchase price min?")

    assert intent["query_mode"] in {"aggregate", "group_by"}
    agg = intent.get("aggregation") or {}
    assert agg.get("function") == "min"


def test_top_n_without_group_column_respects_n_limit():
    """Top 5 with no grouping dimension should still return limit=5, not 200."""
    intent = build_sql_intent("Show the top 5 most expensive PO records.")

    assert intent["limit"] == 5


def test_sql_excel_export_has_question_and_result_sheets():
    """SQL result exports must keep the two-sheet contract."""
    payload = {
        "sql_map": {"PO": "SELECT 1 AS value"},
        "dataframes": {"PO": pd.DataFrame([{"value": 1}])},
        "plan": {
            "strategy": "single_table",
            "tables": ["PO"],
            "intent": {"query_mode": "list", "limit": 200},
        },
    }

    excel_bytes = build_sql_results_excel(payload, question="Show PO records")
    workbook = pd.ExcelFile(BytesIO(excel_bytes))

    assert workbook.sheet_names == ["question", "result"]
    question_df = pd.read_excel(workbook, sheet_name="question")
    result_df = pd.read_excel(workbook, sheet_name="result")
    assert question_df.loc[0, "question"] == "Show PO records"
    assert result_df.loc[0, "value"] == 1
