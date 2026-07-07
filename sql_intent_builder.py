"""
SQL intent extraction.

This module converts a natural-language question into a structured and safe SQL intent.
It uses strong deterministic rules first, then optionally lets the LLM refine the result.
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional
import re

from .config import DEFAULT_LIMIT, EXPORT_SQL_MAX_ROWS, MAX_LIMIT, SQL_INTENT_SYSTEM_PROMPT
from .schema_registry import (
    get_tables,
    get_table_info,
    get_columns,
    full_schema_prompt,
    infer_tables_and_columns,
    is_numeric_column,
    is_date_column,
)
from .text_utils import extract_first_json_object, normalize_text


# -----------------------------------------------------------------------------
# Generic helpers
# -----------------------------------------------------------------------------
def _safe_limit(value: Any, default: int = DEFAULT_LIMIT) -> int:
    """Parse and clamp user/model-provided limits to the configured range."""
    try:
        parsed = int(value)
    except Exception:
        parsed = default
    return max(1, min(parsed, MAX_LIMIT))


def _extract_top_n(question: str, default: int = 10) -> int:
    """Extract an explicit Top N value, falling back to the business default."""
    q = normalize_text(question)
    m = re.search(r"\btop\s+(\d+)\b", q)
    if not m:
        m = re.search(r"\b(\d+)\s+(?:best|largest|highest|meilleurs|meilleures|plus)\b", q)
    if m:
        return _safe_limit(m.group(1), default)
    return default


def _extract_years(question: str) -> List[int]:
    """Extract four-digit years that can be mapped to date filters."""
    return [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", question)]


def _extract_relative_period(question: str) -> Optional[Dict[str, Any]]:
    """Extract relative date periods such as last 6 months."""
    q = normalize_text(question)
    patterns = [
        (r"(?:last|past|previous)\s+(\d+)\s+day", "last_n_days"),
        (r"(?:last|past|previous)\s+(\d+)\s+month", "last_n_months"),
        (r"(?:last|past|previous)\s+(\d+)\s+year", "last_n_years"),
        (r"(?:derniers|dernieres|dernier|derniere)\s+(\d+)\s+jour", "last_n_days"),
        (r"(?:derniers|dernieres|dernier|derniere)\s+(\d+)\s+mois", "last_n_months"),
        (r"(?:dernieres|derniers|derniere|dernier)\s+(\d+)\s+an", "last_n_years"),
    ]
    for pattern, operator in patterns:
        match = re.search(pattern, q)
        if match:
            return {"operator": operator, "value": int(match.group(1))}
    return None


def _extract_quoted_values(question: str) -> List[str]:
    """Return exact values enclosed in single or double quotes."""
    matches = re.findall(r'"([^"]+)"|\'([^\']+)\'', question)
    return [a or b for a, b in matches if (a or b)]


def _extract_code_like_values(question: str) -> List[str]:
    """
    Extract likely codes / references / part numbers / UNSPSC values.
    """
    raw_candidates = re.findall(r"\b[A-Za-z0-9/_\-]{3,}\b", question)
    candidates: List[str] = []
    for candidate in raw_candidates:
        # Keep real business identifiers and avoid ordinary words such as
        # "suppliers", "compare", or "purchase" being treated as part numbers.
        has_digit = any(ch.isdigit() for ch in candidate)
        has_separator = any(ch in candidate for ch in "/_-")
        is_upper_code = candidate.upper() == candidate and any(ch.isalpha() for ch in candidate)
        if has_digit or has_separator or is_upper_code:
            candidates.append(candidate)
    return list(dict.fromkeys(candidates))


def _question_requests_full_list(question: str) -> bool:
    """Detect wording that asks for a complete/list-style result."""
    q = normalize_text(question)
    return any(x in q for x in [
        "show me all", "give me all", "full list", "complete list", "all ",
        "tous", "toutes", "liste complète", "liste complete"
    ])


def _question_requests_distinct(question: str) -> bool:
    """Detect distinct/unique value requests."""
    q = normalize_text(question)
    return any(x in q for x in ["distinct", "unique", "different", "valeurs distinctes"])


def _question_requests_distribution(question: str) -> bool:
    """Detect grouped distribution or breakdown requests."""
    q = normalize_text(question)
    return any(x in q for x in [
        "distribution", "split", "breakdown", "group by", "répartition",
        " per ", " by ", " par ", "by country", "by supplier", "by customer",
        "by manufacturer", "by part", "by unspsc",
    ])


def _question_requests_top(question: str) -> bool:
    """Detect ranking questions such as top/highest/largest."""
    q = normalize_text(question)
    return any(x in q for x in [
        "top ", "largest", "highest", "biggest", "best",
        "meilleur", "meilleure", "plus eleve", "plus élevé", "plus grand",
    ])


def _question_requests_average(question: str) -> bool:
    """Detect average/mean aggregation requests."""
    q = normalize_text(question)
    return any(x in q for x in ["average", "avg", "mean", "moyenne", "moyen"])


def _question_requests_total(question: str) -> bool:
    """Detect total/sum aggregation requests."""
    q = normalize_text(question)
    # Unambiguous aggregation signals — always True when present.
    if any(x in q for x in ["total", "sum", "somme", "revenue"]):
        return True
    # "amount", "montant" are sum signals ONLY when the question does NOT contain a
    # numeric comparison operator (>, <, >=, <=, "supérieur", …).
    # Comparison operators indicate a filter context ("records with amount > 100"),
    # not an aggregation request ("top suppliers by amount").
    _field_tokens = ["amount", "montant"]
    if not any(x in q for x in _field_tokens):
        return False
    _has_comparison = bool(re.search(
        r"[><]=?|!=|"
        r"\b(above|over|greater|more than|at least|below|under|less|"
        r"superieur|inferieur|plus grand|plus petit|au moins|au plus)\b",
        q,
    ))
    return not _has_comparison


def _question_requests_min(question: str) -> bool:
    """Detect minimum/lowest aggregation requests."""
    q = normalize_text(question)
    # Use word-boundary regex so "min" at end of sentence (e.g. "what is the min?")
    # is detected even without a trailing space.
    return bool(re.search(r"\bmin\b", q)) or any(
        x in q for x in ["minimum", "lowest", "smallest", "plus bas", "plus faible"]
    )


def _question_requests_max(question: str) -> bool:
    """Detect maximum/highest aggregation requests."""
    q = normalize_text(question)
    # Word-boundary regex handles "what is the max?" without trailing space.
    # normalize_text strips accents so "élevé" → "eleve" and "élevée" → "elevee".
    return bool(re.search(r"\bmax\b", q)) or any(
        x in q for x in ["maximum", "highest", "largest", "plus haut", "plus eleve", "plus elevee"]
    )


def _question_requests_latest(question: str) -> bool:
    """Detect latest-record requests while excluding relative periods."""
    if _extract_relative_period(question):
        return False
    q = normalize_text(question)
    return any(x in q for x in ["latest", "most recent", "dernier", "last record", "last purchase", "last sale"])


def _question_requests_exists(question: str) -> bool:
    """Detect existence checks such as 'does X exist'."""
    q = normalize_text(question)
    return any(x in q for x in ["exists", "exist", "existe", "is there", "y a-t-il", "y a t il"])


def _question_requests_count(question: str) -> bool:
    """Detect count/number-of questions."""
    q = normalize_text(question)
    return (
        bool(re.search(r"\b(how many|combien|count|number of)\b", q))
        or "nombre de" in q
        or "nbre" in q
    )


def _contains_any(q: str, terms: List[str]) -> bool:
    """Return True when any raw term is present in normalized text."""
    return any(t in q for t in terms)


def _prioritize_tables_for_question(question: str, tables: List[str]) -> List[str]:
    """Move the most likely business table first using high-signal wording."""
    q = normalize_text(question)
    ordered = [str(t).strip().upper() for t in tables if str(t).strip().upper() in get_tables()]
    if not ordered:
        ordered = ["MD"]

    preferred = None
    if any(x in q for x in ["pir", "manufacturer", "manufactured", "fabricant", "fabricants"]):
        preferred = "PIR"
    elif any(x in q for x in ["purchase", "purchased", "buying", "procurement", "supplier", "suppliers", "vendor", "achat", "achats", "fournisseur", "fournisseurs"]):
        preferred = "PO"
    elif any(x in q for x in ["sales", "sale", "sold", "ordered", "customer", "customers", "vente", "ventes", "client", "clients"]):
        preferred = "SO"
    elif "unspsc" in q:
        preferred = "MD"

    if preferred and preferred in get_tables():
        return [preferred] + [table for table in ordered if table != preferred]
    return ordered


# -----------------------------------------------------------------------------
# Table / column helpers
# -----------------------------------------------------------------------------
def _default_identifier_column(table: str) -> str:
    """Return the preferred identifier column for a registered table."""
    table = str(table).strip().upper()
    info = get_table_info(table)
    main_ids = info.get("main_identifiers", [])
    if main_ids:
        return main_ids[0]
    return get_columns(table)[0]


def _default_date_column(table: str) -> Optional[str]:
    """Return the best date column for year and relative-period filters."""
    table = str(table).strip().upper()
    # strong preference by business meaning
    preferred = {
        "MD": ["lastHarmonizedDate_cleaned"],
        "SO": ["soDate_cleaned", "soDeliveryDate_cleaned", "Last_Updated_Date_cleaned"],
        "PO": ["poDate", "lastHarmonizedDate_parse", "HarmonizedDate_parse", "Last_UpdatedDate_cleaned"],
        "PIR": ["ValidFrom_cleaned", "ValidFrom_parsed", "ValidFrom", "priceValidUntil_cleaned", "Last Updated Date"],
    }
    for c in preferred.get(table, []):
        if c in get_columns(table):
            return c
        
    for c in get_columns(table):
        if is_date_column(table, c):
            return c
    return None


def _default_numeric_price_column(table: str) -> Optional[str]:
    """Return the best numeric metric column for price/amount analytics."""
    table = str(table).strip().upper()

    preferred_by_table = {
        "SO": ["soNetPrice_EUR"],
        "PO": ["poNetOrderPrice_EUR", "poNetOrderPrice"],
        "PIR": ["EINEnetPrice_EUR", "netOrderPrice_EUR", "EINEnetPrice", "unitPrice", "orderPrice"],
        "MD": [],
    }

    for c in preferred_by_table.get(table, []):
        if c in get_columns(table):
            return c

    for c in get_columns(table):
        if is_numeric_column(table, c) and "price" in c.lower():
            return c

    for c in get_columns(table):
        if is_numeric_column(table, c):
            return c

    return None


def _default_numeric_value_column(table: str) -> Optional[str]:
    """Return the best total/value metric column for amount-style analytics."""
    table = str(table).strip().upper()

    preferred_by_table = {
        "SO": ["soLineItem_EUR", "EUR", "soNetValue"],
        "PO": ["poLineItem_EUR", "EUR", "poNetOrderValue"],
        "PIR": ["netOrderValue", "conditionAmount"],
        "MD": [],
    }

    for c in preferred_by_table.get(table, []):
        if c in get_columns(table) and is_numeric_column(table, c):
            return c

    value_tokens = ["value", "amount", "lineitem", "line_item", "eur", "usd"]
    for c in get_columns(table):
        c_norm = normalize_text(c).replace(" ", "")
        if is_numeric_column(table, c) and any(token in c_norm for token in value_tokens):
            return c

    return _default_numeric_price_column(table)


def _default_metric_column(question: str, table: str, func: Optional[str]) -> Optional[str]:
    """Choose a metric column according to aggregation semantics."""
    q = normalize_text(question)
    if func == "sum":
        return _default_numeric_value_column(table)
    if any(token in q for token in ["amount", "value", "revenue", "line item", "montant", "valeur"]):
        return _default_numeric_value_column(table)
    return _default_numeric_price_column(table)


def _default_group_column(question: str, table: str) -> Optional[str]:
    """Infer the business dimension requested for grouped analytics."""
    q = normalize_text(question)
    table = str(table).strip().upper()

    mapping = {
        "MD": [
            (["unspsc"], "UNSPSC"),
            (["part", "parts", "reference", "references", "master code"], "MasterCode_cleaned"),
            (["productlifecycle", "life cycle", "lifecycle"], "productLifeCycle"),
            (["leadingsite", "leading site"], "LeadingSite"),
            (["quality"], "quality"),
            (["familyname", "family"], "familyName"),
            (["designauthority", "design authority"], "designAuthority"),
            (["dataqualitystatus", "data quality"], "DataQualityStatus"),
            (["masterparttype", "part type", "captivity"], "MasterPartType"),
        ],
        "SO": [
            (["customer name", "customer", "customers", "client", "clients"], "soCustomerName1"),
            (["country", "countries", "pays"], "Country"),
            (["part", "parts", "reference", "references", "master code"], "MasterCode_cleaned"),
            (["classification"], "soClassification"),
            (["year"], "soDate_cleaned"),
        ],
        "PO": [
            (["supplier name", "supplier", "suppliers", "vendor", "fournisseur", "fournisseurs"], "poSupplierName1"),
            (["country", "countries", "pays"], "Country"),
            (["part", "parts", "reference", "references", "master code"], "MasterCode_cleaned"),
            (["plant"], "Plant Name"),
            (["year"], "poDate"),
        ],
        "PIR": [
            (["manufacturer", "manufacturers", "fabricant", "fabricants"], "manufacturedBy"),
            (["country", "countries", "pays"], "Country"),
            (["part", "parts", "reference", "references", "master code"], "MasterCode_cleaned"),
            (["plant"], "Plant Name"),
            (["year"], "ValidFrom_cleaned"),
        ],
    }

    for tokens, col in mapping.get(table, []):
        if any(token in q for token in tokens) and col in get_columns(table):
            return col

    return None


def _default_filter_column(question: str, table: str) -> Optional[str]:
    """Infer the best column for generic quoted-value filters."""
    q = normalize_text(question)
    table = str(table).strip().upper()

    mapping = {
        "MD": [
            (["unspsc"], "UNSPSC"),
            (["quality"], "quality"),
            (["leadingsite", "leading site"], "LeadingSite"),
            (["familyname", "family"], "familyName"),
            (["designauthority", "design authority"], "designAuthority"),
            (["dataqualitystatus", "data quality"], "DataQualityStatus"),
            (["masterparttype", "part type", "captivity"], "MasterPartType"),
        ],
        "SO": [
            (["customer name", "customer"], "soCustomerName1"),
            (["country"], "Country"),
            (["part", "reference"], "MasterCode_cleaned"),
        ],
        "PO": [
            (["supplier name", "supplier", "vendor", "fournisseur"], "poSupplierName1"),
            (["country"], "Country"),
            (["part", "reference"], "MasterCode_cleaned"),
        ],
        "PIR": [
            (["manufacturer"], "manufacturedBy"),
            (["country"], "Country"),
            (["part", "reference"], "MasterCode_cleaned"),
        ],
    }

    for tokens, col in mapping.get(table, []):
        if any(token in q for token in tokens) and col in get_columns(table):
            return col

    return None


def _filter_column_for_field(table: str, field: str) -> Optional[str]:
    """Map an explicit business filter field to a registered column."""
    table = str(table).strip().upper()
    field = normalize_text(field)

    mapping = {
        "MD": {
            "unspsc": "UNSPSC",
            "quality": "quality",
            "lifecycle": "productLifeCycle",
            "life cycle": "productLifeCycle",
            "leading site": "LeadingSite",
            "family": "familyName",
            "design authority": "designAuthority",
            "data quality": "DataQualityStatus",
            "part type": "MasterPartType",
            "part": "MasterCode_cleaned",
            "reference": "MasterCode_cleaned",
        },
        "SO": {
            "customer": "soCustomerName1",
            "client": "soCustomerName1",
            "country": "Country",
            "pays": "Country",
            "part": "MasterCode_cleaned",
            "reference": "MasterCode_cleaned",
            "classification": "soClassification",
        },
        "PO": {
            "supplier": "poSupplierName1",
            "vendor": "poSupplierName1",
            "fournisseur": "poSupplierName1",
            "country": "Country",
            "pays": "Country",
            "part": "MasterCode_cleaned",
            "reference": "MasterCode_cleaned",
            "plant": "Plant Name",
            "classification": "poClassification",
        },
        "PIR": {
            "manufacturer": "manufacturedBy",
            "fabricant": "manufacturedBy",
            "country": "Country",
            "pays": "Country",
            "part": "MasterCode_cleaned",
            "reference": "MasterCode_cleaned",
            "plant": "Plant Name",
        },
    }

    for token, column in mapping.get(table, {}).items():
        if token in field and column in get_columns(table):
            return column
    return None


def _explicit_filter_fields() -> Dict[str, List[str]]:
    """List supported business filter fields and their natural-language terms."""
    return {
        "supplier": ["supplier", "vendor", "fournisseur"],
        "customer": ["customer", "client"],
        "manufacturer": ["manufacturer", "fabricant"],
        "country": ["country", "countries", "pays"],
        "part": ["part", "reference", "master code", "mastercode"],
        "plant": ["plant"],
        "classification": ["classification"],
        "quality": ["quality"],
        "lifecycle": ["lifecycle", "life cycle"],
        "unspsc": ["unspsc"],
    }


def _extract_field_quoted_values(question: str, field_terms: List[str]) -> List[str]:
    """Extract values from patterns like supplier "ABC" or country 'France'."""
    values: List[str] = []
    for term in field_terms:
        pattern = rf"\b{re.escape(term)}\b\s*(?:is|=|:|in|of|for)?\s*[\"']([^\"']+)[\"']"
        for match in re.finditer(pattern, question, flags=re.IGNORECASE):
            values.append(match.group(1).strip())
    return list(dict.fromkeys(v for v in values if v))


_KNOWN_COUNTRIES = {
    "france": "France",
    "germany": "Germany",
    "italy": "Italy",
    "spain": "Spain",
    "belgium": "Belgium",
    "netherlands": "Netherlands",
    "poland": "Poland",
    "india": "India",
    "china": "China",
    "usa": "USA",
    "united states": "United States",
    "uk": "UK",
    "united kingdom": "United Kingdom",
    "canada": "Canada",
    "mexico": "Mexico",
    "brazil": "Brazil",
    "australia": "Australia",
}


def _extract_unquoted_country_values(question: str) -> List[str]:
    """Extract common country names when the question explicitly mentions country."""
    q = normalize_text(question)
    if not any(token in q for token in ["country", "countries", "pays"]):
        return []
    values = []
    for normalized, label in _KNOWN_COUNTRIES.items():
        if re.search(rf"\b{re.escape(normalized)}\b", q):
            values.append(label)
    return list(dict.fromkeys(values))


def _numeric_operator_from_text(operator_text: str) -> Optional[str]:
    """Map natural-language comparison wording to a validated SQL operator."""
    op = normalize_text(operator_text)
    mapping = {
        ">": "gt",
        ">=": "gte",
        "<": "lt",
        "<=": "lte",
        "=": "equals",
        "above": "gt",
        "over": "gt",
        "greater than": "gt",
        "more than": "gt",
        "at least": "gte",
        "below": "lt",
        "under": "lt",
        "less than": "lt",
        "at most": "lte",
        "maximum": "lte",
        "minimum": "gte",
    }
    return mapping.get(op)


def _infer_numeric_filters(question: str, tables: List[str]) -> List[Dict[str, Any]]:
    """Infer simple metric comparisons such as price > 100."""
    q = normalize_text(question)
    if not any(token in q for token in ["price", "prix", "amount", "value", "cost", "quantity", "qty"]):
        return []

    filters: List[Dict[str, Any]] = []
    comparison_pattern = (
        r"(price|prix|amount|value|cost|quantity|qty)\s*"
        r"(>=|<=|>|<|=|above|over|greater than|more than|at least|below|under|less than|at most)"
        r"\s*([0-9]+(?:[.,][0-9]+)?)"
    )
    matches = list(re.finditer(comparison_pattern, q))
    if not matches:
        return []

    for table in tables:
        metric_col = _default_numeric_price_column(table)
        if not metric_col:
            continue
        for match in matches[:4]:
            operator = _numeric_operator_from_text(match.group(2))
            if not operator:
                continue
            raw_value = match.group(3).replace(",", ".")
            value = float(raw_value) if "." in raw_value else int(raw_value)
            filters.append({
                "table": table,
                "column": metric_col,
                "operator": operator,
                "value": value,
            })

    return filters


def _infer_explicit_field_filters(question: str, tables: List[str]) -> List[Dict[str, Any]]:
    """Infer field-specific filters from explicit quoted values."""
    filters: List[Dict[str, Any]] = []
    fields = _explicit_filter_fields()

    for table in tables:
        table = str(table).strip().upper()
        for field, terms in fields.items():
            column = _filter_column_for_field(table, field)
            if not column:
                continue
            for value in _extract_field_quoted_values(question, terms)[:8]:
                filters.append({
                    "table": table,
                    "column": column,
                    "operator": "equals" if field != "part" else "contains",
                    "value": value,
                })

        country_col = _filter_column_for_field(table, "country")
        if country_col:
            for value in _extract_unquoted_country_values(question):
                filters.append({
                    "table": table,
                    "column": country_col,
                    "operator": "equals",
                    "value": value,
                })

    return filters


# -----------------------------------------------------------------------------
# Query mode detection
# -----------------------------------------------------------------------------
def _default_query_mode(question: str) -> str:
    """Classify the SQL result shape requested by the user question."""
    q = normalize_text(question)

    # very important priority
    if _question_requests_distinct(question) and _question_requests_count(question):
        return "count_distinct"

    if _question_requests_latest(question):
        return "latest_record"

    if _question_requests_exists(question):
        return "exists"

    # analytical grouped requests
    if _question_requests_top(question) and _question_requests_distribution(question):
        return "group_by"

    if _question_requests_top(question) and _contains_any(q, [" by ", " per ", " par "]):
        return "group_by"

    if _question_requests_distribution(question) and _question_requests_count(question):
        return "group_by"

    if _question_requests_distribution(question) and _question_requests_average(question):
        return "group_by"

    if _question_requests_distribution(question) and _question_requests_total(question):
        return "group_by"

    if _question_requests_distribution(question) and (
        _question_requests_min(question) or _question_requests_max(question)
    ):
        return "group_by"

    if _question_requests_top(question):
        return "top_n"

    if _question_requests_count(question):
        return "count"

    if _question_requests_distinct(question):
        return "distinct_values"

    if _question_requests_average(question) or _question_requests_min(question) or _question_requests_max(question) or _question_requests_total(question):
        return "aggregate"

    return "list"


# -----------------------------------------------------------------------------
# Aggregation helpers
# -----------------------------------------------------------------------------
def _default_aggregation(question: str, tables: List[str]) -> Optional[Dict[str, Any]]:
    """Infer the default aggregation function and metric column."""
    q = normalize_text(question)

    func = None
    if _question_requests_average(question):
        func = "avg"
    elif _question_requests_min(question):
        func = "min"
    elif _question_requests_max(question):
        func = "max"
    elif _question_requests_total(question):
        func = "sum"
    elif _question_requests_top(question) and any(
        token in q for token in ["price", "cost", "amount", "value", "prix", "cout", "montant", "valeur"]
    ):
        func = "sum"

    if not func:
        return None

    for table in tables:
        metric_col = _default_metric_column(question, table, func)
        if metric_col:
            return {
                "function": func,
                "table": table,
                "column": metric_col,
            }

    return None


# -----------------------------------------------------------------------------
# Filter inference
# -----------------------------------------------------------------------------
def _infer_filters(question: str, tables: List[str]) -> List[Dict[str, Any]]:
    """Infer deterministic filters from dates, quoted values, codes, and metrics."""
    q = normalize_text(question)
    quoted_values = _extract_quoted_values(question)
    code_values = _extract_code_like_values(question)
    years = _extract_years(question)
    relative_period = _extract_relative_period(question)

    filters: List[Dict[str, Any]] = []
    filters.extend(_infer_explicit_field_filters(question, tables))
    filters.extend(_infer_numeric_filters(question, tables))

    for table in tables:
        table = str(table).strip().upper()

        # explicit UNSPSC
        if "unspsc" in q and "UNSPSC" in get_columns(table):
            unspsc_codes = [c for c in code_values if c.isdigit() and 6 <= len(c) <= 8]
            if unspsc_codes:
                filters.append({
                    "table": table,
                    "column": "UNSPSC",
                    "operator": "equals",
                    "value": unspsc_codes[0],
                })

        # date/year filters
        date_col = _default_date_column(table)
        if date_col and relative_period:
            filters.append({
                "table": table,
                "column": date_col,
                "operator": relative_period["operator"],
                "value": relative_period["value"],
            })
        elif date_col and years:
            if len(years) >= 2:
                filters.append({
                    "table": table,
                    "column": date_col,
                    "operator": "between_years",
                    "value": [years[0], years[1]],
                })
            else:
                filters.append({
                    "table": table,
                    "column": date_col,
                    "operator": "between_years",
                    "value": [years[0], years[0]],
                })

        # generic quoted text fallback when no explicit field-specific filter was found
        target_col = _default_filter_column(question, table)
        if target_col and quoted_values:
            already_has_target = any(
                f.get("table") == table and f.get("column") == target_col
                for f in filters
            )
            if not already_has_target:
                filters.append({
                    "table": table,
                    "column": target_col,
                    "operator": "equals",
                    "value": quoted_values[0],
                })

    # explicit part/reference code filter
    if any(x in q for x in ["part ", "for part", "reference", "ref ", "mastercode", "code article"]):
        noise_codes = {
            "sales", "purchase", "orders", "order", "records", "record", "supplier",
            "customer", "country", "france", "germany", "months", "years",
            # Table aliases must never be used as part-number codes
            "md", "so", "po", "pir",
        }
        for table in tables:
            table = str(table).strip().upper()
            identifier_col = _default_identifier_column(table)
            if any(
                f.get("table") == table and f.get("column") == identifier_col
                for f in filters
            ):
                continue
            code_candidates = [
                c for c in code_values
                if not (c.isdigit() and 6 <= len(c) <= 8)
                and normalize_text(c) not in noise_codes
            ]
            if code_candidates:
                filters.append({
                    "table": table,
                    "column": identifier_col,
                    "operator": "contains",
                    "value": code_candidates[0],
                })

    # deduplicate
    unique_filters = []
    seen = set()
    for f in filters:
        key = (f["table"], f["column"], f["operator"], str(f["value"]))
        if key not in seen:
            seen.add(key)
            unique_filters.append(f)

    return unique_filters[:12]


def _infer_filter_groups(question: str, tables: List[str]) -> List[Dict[str, Any]]:
    """
    Deterministic support for simple OR groups such as:
    - country France or Germany
    - supplier "A" or "B"
    More complex nested groups can still come from the LLM and are sanitized.
    """
    q = normalize_text(question)
    if not any(token in q for token in [" or ", " ou "]):
        return []

    groups: List[Dict[str, Any]] = []
    fields = _explicit_filter_fields()

    for table in tables:
        table = str(table).strip().upper()

        for field, terms in fields.items():
            target_col = _filter_column_for_field(table, field)
            if not target_col:
                continue

            values = _extract_field_quoted_values(question, terms)
            if field == "country":
                values.extend(_extract_unquoted_country_values(question))
            values = list(dict.fromkeys(v for v in values if v))

            if len(values) < 2:
                continue

            groups.append({
                "logic": "OR",
                "filters": [
                    {
                        "table": table,
                        "column": target_col,
                        "operator": "equals" if field != "part" else "contains",
                        "value": value,
                    }
                    for value in values[:8]
                ],
                "groups": [],
            })

        if groups:
            continue

        quoted_values = _extract_quoted_values(question)
        target_col = _default_filter_column(question, table)
        if target_col and len(quoted_values) >= 2:
            groups.append({
                "logic": "OR",
                "filters": [
                    {
                        "table": table,
                        "column": target_col,
                        "operator": "equals",
                        "value": value,
                    }
                    for value in quoted_values[:8]
                ],
                "groups": [],
            })

    return groups[:4]


def _drop_filters_covered_by_groups(intent: Dict[str, Any]) -> Dict[str, Any]:
    """Remove duplicate flat filters already represented inside filter groups."""
    grouped_keys = set()

    def collect(group: Dict[str, Any]) -> None:
        if not isinstance(group, dict):
            return
        for f in group.get("filters", []):
            grouped_keys.add((
                str(f.get("table", "")).strip().upper(),
                f.get("column"),
                f.get("operator", "equals"),
                str(f.get("value")),
            ))
        for child in group.get("groups", []):
            collect(child)

    for group in intent.get("filter_groups", []):
        collect(group)

    if not grouped_keys:
        return intent

    filtered = []
    for f in intent.get("filters", []):
        key = (
            str(f.get("table", "")).strip().upper(),
            f.get("column"),
            f.get("operator", "equals"),
            str(f.get("value")),
        )
        if key not in grouped_keys:
            filtered.append(f)

    intent = dict(intent)
    intent["filters"] = filtered
    return intent


def _first_unspsc_code(question: str) -> Optional[str]:
    """Return the first UNSPSC-like code explicitly mentioned in the question."""
    if "unspsc" not in normalize_text(question):
        return None
    for candidate in _extract_code_like_values(question):
        if candidate.isdigit() and 6 <= len(candidate) <= 8:
            return candidate
    return None


def _date_filters_for_table(question: str, table: str) -> List[Dict[str, Any]]:
    """Build date filters for one table without applying dates to unrelated tables."""
    years = _extract_years(question)
    relative_period = _extract_relative_period(question)
    date_col = _default_date_column(table)
    if not date_col:
        return []
    if relative_period:
        return [{
            "table": table,
            "column": date_col,
            "operator": relative_period["operator"],
            "value": relative_period["value"],
        }]
    if years:
        year_range = [years[0], years[1]] if len(years) >= 2 else [years[0], years[0]]
        return [{
            "table": table,
            "column": date_col,
            "operator": "between_years",
            "value": year_range,
        }]
    return []


def _part_filters_for_table(question: str, table: str) -> List[Dict[str, Any]]:
    """Build a part/reference filter for a specific table when a code is present."""
    q = normalize_text(question)
    if not any(x in q for x in ["part ", "parts ", "for part", "reference", "ref ", "mastercode"]):
        return []

    code_candidates = [
        c for c in _extract_code_like_values(question)
        if not (c.isdigit() and 6 <= len(c) <= 8)
    ]
    if not code_candidates:
        return []

    return [{
        "table": table,
        "column": _default_identifier_column(table),
        "operator": "contains",
        "value": code_candidates[0],
    }]


# -----------------------------------------------------------------------------
# Rule-based intent
# -----------------------------------------------------------------------------
def _rule_based_intent(question: str) -> Dict[str, Any]:
    """Build a deterministic SQL intent before optional LLM refinement."""
    inferred = infer_tables_and_columns(question)
    tables = _prioritize_tables_for_question(
        question,
        [str(t).strip().upper() for t in list(inferred.keys())[:3]] or ["MD"],
    )
    primary_table = tables[0]

    q = normalize_text(question)
    query_mode = _default_query_mode(question)

    full_list_requested = _question_requests_full_list(question)
    limit = MAX_LIMIT if full_list_requested else DEFAULT_LIMIT

    default_cols = inferred.get(primary_table) or list(get_table_info(primary_table)["default_select"])
    columns = [{"table": primary_table, "column": c} for c in default_cols[:6] if c in get_columns(primary_table)]

    # -------------------------------------------------------------------------
    # HIGH PRIORITY SPECIAL RULES
    # -------------------------------------------------------------------------

    # How many UNSPSC codes / categories do we have? (with or without "distinct" keyword)
    # A specific UNSPSC code in the question means the user asks "how many parts have
    # UNSPSC X?" which is handled by the generic count path below.
    # "How many parts per UNSPSC?" has _question_requests_distribution → handled by group_by.
    if (
        "unspsc" in q
        and _question_requests_count(question)
        and not _question_requests_distribution(question)
    ):
        unspsc_code_early = _first_unspsc_code(question)
        if not unspsc_code_early:
            return {
                "query_mode": "count_distinct",
                "tables": ["MD"],
                "columns": [{"table": "MD", "column": "UNSPSC"}],
                "filters": [],
                "aggregation": None,
                "group_by": [],
                "order_by": [],
                "limit": 1,
                "join_mode": "single_table",
                "reason": "count distinct UNSPSC categories in MD",
            }

    # Supplier / vendor count → always count distinct suppliers, not PO rows.
    if _question_requests_count(question) and any(x in q for x in ["supplier", "suppliers", "vendor", "fournisseur", "fournisseurs"]):
        filters = _part_filters_for_table(question, "PO")
        return {
            "query_mode": "count_distinct",
            "tables": ["PO"],
            "columns": [{"table": "PO", "column": "poSupplierName1"}],
            "filters": filters + _date_filters_for_table(question, "PO"),
            "aggregation": None,
            "group_by": [],
            "order_by": [],
            "limit": 1,
            "join_mode": "single_table",
            "reason": "count distinct suppliers",
        }

    # Customer / client count → always count distinct customers, not SO rows.
    if _question_requests_count(question) and any(x in q for x in ["customer", "customers", "client", "clients"]):
        filters = _part_filters_for_table(question, "SO")
        return {
            "query_mode": "count_distinct",
            "tables": ["SO"],
            "columns": [{"table": "SO", "column": "soCustomerName1"}],
            "filters": filters + _date_filters_for_table(question, "SO"),
            "aggregation": None,
            "group_by": [],
            "order_by": [],
            "limit": 1,
            "join_mode": "single_table",
            "reason": "count distinct customers",
        }

    # Manufacturer count → count distinct manufacturers from PIR, not PIR rows.
    if _question_requests_count(question) and any(x in q for x in ["manufacturer", "manufacturers", "fabricant", "fabricants"]):
        manufacturer_col = "manufacturedBy" if "manufacturedBy" in get_columns("PIR") else _default_identifier_column("PIR")
        if manufacturer_col in get_columns("PIR"):
            filters = _part_filters_for_table(question, "PIR")
            return {
                "query_mode": "count_distinct",
                "tables": ["PIR"],
                "columns": [{"table": "PIR", "column": manufacturer_col}],
                "filters": filters + _date_filters_for_table(question, "PIR"),
                "aggregation": None,
                "group_by": [],
                "order_by": [],
                "limit": 1,
                "join_mode": "single_table",
                "reason": "count distinct manufacturers from PIR",
            }

    unspsc_code = _first_unspsc_code(question)

    # UNSPSC purchasing analytics: classify in MD, measure and group in PO.
    if unspsc_code and any(x in q for x in ["supplier", "suppliers", "vendor", "fournisseur"]) and any(
        x in q for x in ["purchase", "purchased", "po", "buying", "procurement", "achat"]
    ):
        metric_col = _default_metric_column(question, "PO", "sum") or _default_identifier_column("PO")
        return {
            "query_mode": "group_by",
            "tables": ["MD", "PO"],
            "columns": [{"table": "PO", "column": "poSupplierName1"}],
            "filters": [
                {"table": "MD", "column": "UNSPSC", "operator": "equals", "value": unspsc_code},
                *_date_filters_for_table(question, "PO"),
            ],
            "aggregation": {"function": "sum", "table": "PO", "column": metric_col},
            "group_by": [{"table": "PO", "column": "poSupplierName1"}],
            "order_by": [],
            "limit": _extract_top_n(question, 10),
            "join_mode": "join",
            "reason": "suppliers ranked by purchase amount for an UNSPSC class",
        }

    # UNSPSC sales/customer analytics: classify in MD, measure or list in SO.
    if unspsc_code and any(x in q for x in ["customer", "customers", "client", "bought", "ordered", "sales", "sale"]):
        filters = [
            {"table": "MD", "column": "UNSPSC", "operator": "equals", "value": unspsc_code},
            *_date_filters_for_table(question, "SO"),
        ]
        if _question_requests_top(question) or any(x in q for x in ["amount", "value", "revenue"]):
            metric_col = _default_metric_column(question, "SO", "sum") or _default_identifier_column("SO")
            return {
                "query_mode": "group_by",
                "tables": ["MD", "SO"],
                "columns": [{"table": "SO", "column": "soCustomerName1"}],
                "filters": filters,
                "aggregation": {"function": "sum", "table": "SO", "column": metric_col},
                "group_by": [{"table": "SO", "column": "soCustomerName1"}],
                "order_by": [],
                "limit": _extract_top_n(question, 10),
                "join_mode": "join",
                "reason": "customers ranked by sales amount for an UNSPSC class",
            }
        return {
            "query_mode": "distinct_values",
            "tables": ["MD", "SO"],
            "columns": [{"table": "SO", "column": "soCustomerName1"}],
            "filters": filters,
            "aggregation": None,
            "group_by": [],
            "order_by": [{"table": "SO", "column": "soCustomerName1", "direction": "asc"}],
            "limit": limit,
            "join_mode": "join",
            "reason": "distinct customers for an UNSPSC class",
        }

    # Compare purchase vs sales with independent aggregates to avoid join distortion.
    # Expanded triggers: "compare", "versus", "vs", "difference", "differentiel".
    # Also infers the aggregation function from question context (avg, sum, min, max).
    _compare_signal = any(
        x in q
        for x in ["compare", "versus", " vs ", "difference", "differentiel", "differential", "comparaison", "comparer"]
    )
    _has_purchase_signal = any(x in q for x in ["purchase", "po", "buying", "achat", "achats"])
    _has_sales_signal = any(x in q for x in ["sales", "sale", "so", "vente", "ventes"])

    if _compare_signal and _has_purchase_signal and _has_sales_signal:
        if _question_requests_total(question):
            _cmp_func = "sum"
        elif _question_requests_min(question):
            _cmp_func = "min"
        elif _question_requests_max(question):
            _cmp_func = "max"
        else:
            _cmp_func = "avg"

        po_metric = _default_metric_column(question, "PO", _cmp_func)
        so_metric = _default_metric_column(question, "SO", _cmp_func)
        if po_metric and so_metric:
            return {
                "query_mode": "aggregate",
                "tables": ["PO", "SO"],
                "columns": [
                    {"table": "PO", "column": po_metric},
                    {"table": "SO", "column": so_metric},
                ],
                "filters": _part_filters_for_table(question, "PO") + _part_filters_for_table(question, "SO"),
                "aggregation": {"function": _cmp_func, "table": "PO", "column": po_metric},
                "per_table_aggregations": {
                    "PO": {"function": _cmp_func, "table": "PO", "column": po_metric},
                    "SO": {"function": _cmp_func, "table": "SO", "column": so_metric},
                },
                "group_by": [],
                "order_by": [],
                "limit": 1,
                "join_mode": "multi_query",
                "reason": f"compare independent {_cmp_func} purchase vs sales for a part",
            }

    # top UNSPSC by parts
    if (
        "unspsc" in q
        and _question_requests_top(question)
        and any(x in q for x in ["part", "parts", "reference", "references"])
    ):
        count_col = "PartNumber" if "PartNumber" in get_columns("MD") else _default_identifier_column("MD")
        return {
            "query_mode": "group_by",
            "tables": ["MD"],
            "columns": [{"table": "MD", "column": "UNSPSC"}],
            "filters": [],
            "aggregation": {
                "function": "count",
                "table": "MD",
                "column": count_col,
            },
            "group_by": [{"table": "MD", "column": "UNSPSC"}],
            "order_by": [],
            "limit": _extract_top_n(question, 10),
            "join_mode": "single_table",
            "reason": "top UNSPSC codes by number of parts",
        }

    # count parts per UNSPSC
    if "unspsc" in q and _question_requests_count(question) and _question_requests_distribution(question):
        count_col = "PartNumber" if "PartNumber" in get_columns("MD") else _default_identifier_column("MD")
        return {
            "query_mode": "group_by",
            "tables": ["MD"],
            "columns": [{"table": "MD", "column": "UNSPSC"}],
            "filters": [],
            "aggregation": {
                "function": "count",
                "table": "MD",
                "column": count_col,
            },
            "group_by": [{"table": "MD", "column": "UNSPSC"}],
            "order_by": [],
            "limit": DEFAULT_LIMIT,
            "join_mode": "single_table",
            "reason": "count parts per UNSPSC",
        }

    # grouped business dimensions
    group_col = _default_group_column(question, primary_table)
    if query_mode == "group_by" and group_col:
        agg = None

        if (
            _question_requests_average(question)
            or _question_requests_total(question)
            or _question_requests_min(question)
            or _question_requests_max(question)
            or _question_requests_top(question)
        ):
            agg = _default_aggregation(question, [primary_table])

        if not agg:
            agg = {
                "function": "count",
                "table": primary_table,
                "column": _default_identifier_column(primary_table),
            }

        return {
            "query_mode": "group_by",
            "tables": [primary_table],
            "columns": [{"table": primary_table, "column": group_col}],
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": agg,
            "group_by": [{"table": primary_table, "column": group_col}],
            "order_by": [],
            "limit": _extract_top_n(question, 10) if _question_requests_top(question) else DEFAULT_LIMIT,
            "join_mode": "single_table",
            "reason": f"grouped analytical question on {primary_table}.{group_col}",
        }

    # top N ordered by metric
    if query_mode == "top_n":
        metric_col = _default_numeric_price_column(primary_table)
        if metric_col:
            cols = [
                {"table": primary_table, "column": c}
                for c in get_table_info(primary_table)["default_select"][:4]
                if c in get_columns(primary_table)
            ]
            if metric_col not in [c["column"] for c in cols]:
                cols.append({"table": primary_table, "column": metric_col})

            return {
                "query_mode": "top_n",
                "tables": [primary_table],
                "columns": cols,
                "filters": _infer_filters(question, [primary_table]),
                "aggregation": None,
                "group_by": [],
                "order_by": [{"table": primary_table, "column": metric_col, "direction": "desc"}],
                "limit": _extract_top_n(question, 10),
                "join_mode": "single_table",
                "reason": f"top N records ordered by metric {metric_col}",
            }

    # aggregate
    if query_mode == "aggregate":
        agg = _default_aggregation(question, [primary_table])
        if agg is None:
            # No valid numeric metric column found – fall back to listing rows so the
            # SQL compiler never receives an aggregate intent with no aggregation spec.
            return {
                "query_mode": "list",
                "tables": [primary_table],
                "columns": columns,
                "filters": _infer_filters(question, [primary_table]),
                "aggregation": None,
                "group_by": [],
                "order_by": [],
                "limit": limit,
                "join_mode": "single_table",
                "reason": "aggregate fallback to list (no numeric metric column found)",
            }

        return {
            "query_mode": "aggregate",
            "tables": [primary_table],
            "columns": [{"table": primary_table, "column": agg["column"]}],
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": agg,
            "group_by": [],
            "order_by": [],
            "limit": 1,
            "join_mode": "single_table",
            "reason": "aggregate question",
        }

    # count
    if query_mode == "count":
        return {
            "query_mode": "count",
            "tables": [primary_table],
            "columns": [{"table": primary_table, "column": _default_identifier_column(primary_table)}],
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": None,
            "group_by": [],
            "order_by": [],
            "limit": 1,
            "join_mode": "single_table",
            "reason": "count question",
        }

    # latest
    if query_mode == "latest_record":
        date_col = _default_date_column(primary_table)
        order_by = []
        if date_col:
            order_by = [{"table": primary_table, "column": date_col, "direction": "desc"}]

        return {
            "query_mode": "latest_record",
            "tables": [primary_table],
            "columns": columns,
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": None,
            "group_by": [],
            "order_by": order_by,
            "limit": 1,
            "join_mode": "single_table",
            "reason": "latest record question",
        }

    # exists
    if query_mode == "exists":
        return {
            "query_mode": "exists",
            "tables": [primary_table],
            "columns": [{"table": primary_table, "column": _default_identifier_column(primary_table)}],
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": None,
            "group_by": [],
            "order_by": [],
            "limit": 1,
            "join_mode": "single_table",
            "reason": "exists question",
        }

    # distinct values
    if query_mode == "distinct_values":
        group_col = _default_group_column(question, primary_table) or default_cols[0]
        return {
            "query_mode": "distinct_values",
            "tables": [primary_table],
            "columns": [{"table": primary_table, "column": group_col}],
            "filters": _infer_filters(question, [primary_table]),
            "aggregation": None,
            "group_by": [],
            "order_by": [{"table": primary_table, "column": group_col, "direction": "asc"}],
            "limit": limit,
            "join_mode": "single_table",
            "reason": "distinct values question",
        }

    # list fallback
    order_by = []
    if _question_requests_max(question) or "highest" in q:
        metric_col = _default_numeric_price_column(primary_table)
        if metric_col:
            order_by = [{"table": primary_table, "column": metric_col, "direction": "desc"}]
    elif _question_requests_min(question) or "lowest" in q:
        metric_col = _default_numeric_price_column(primary_table)
        if metric_col:
            order_by = [{"table": primary_table, "column": metric_col, "direction": "asc"}]

    # When a "top N" was detected but no group column was found, respect the N limit
    # so the user gets 10 rows (or whatever they asked) rather than the default 200.
    fallback_limit = _extract_top_n(question, 10) if _question_requests_top(question) else limit

    return {
        "query_mode": "list",
        "tables": [primary_table],
        "columns": columns,
        "filters": _infer_filters(question, [primary_table]),
        "aggregation": None,
        "group_by": [],
        "order_by": order_by,
        "limit": fallback_limit,
        "join_mode": "single_table",
        "reason": "rule-based list fallback",
    }


# -----------------------------------------------------------------------------
# Sanitizer
# -----------------------------------------------------------------------------
def _sanitize_intent(intent: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalize an intent so only registered schema objects remain."""
    tables = [str(t).strip().upper() for t in intent.get("tables", []) if str(t).strip().upper() in get_tables()]
    if not tables:
        tables = ["MD"]

    sanitized = {
        "query_mode": intent.get("query_mode", "list"),
        "tables": tables,
        "columns": [],
        "filters": [],
        "filter_groups": [],
        "aggregation": intent.get("aggregation"),
        "per_table_aggregations": {},
        "group_by": intent.get("group_by", []),
        "order_by": intent.get("order_by", []),
        "limit": intent.get("limit", DEFAULT_LIMIT),
        "join_mode": intent.get("join_mode", "auto"),
        "reason": intent.get("reason", ""),
    }

    # columns
    raw_cols = intent.get("columns", [])
    for col in raw_cols:
        if isinstance(col, dict):
            table = str(col.get("table", tables[0])).strip().upper()
            column = col.get("column")
        else:
            table = tables[0]
            column = col
        if table in tables and column in get_columns(table):
            sanitized["columns"].append({"table": table, "column": column})

    if not sanitized["columns"]:
        for table in tables:
            for col in get_table_info(table)["default_select"]:
                if col in get_columns(table):
                    sanitized["columns"].append({"table": table, "column": col})

    # filters
    for f in intent.get("filters", []):
        table = str(f.get("table", tables[0])).strip().upper()
        column = f.get("column")
        operator = f.get("operator", "equals")
        if table in tables and column in get_columns(table):
            sanitized["filters"].append({
                "table": table,
                "column": column,
                "operator": operator,
                "value": f.get("value"),
            })

    def sanitize_group(group: Dict[str, Any], depth: int = 0) -> Optional[Dict[str, Any]]:
        if not isinstance(group, dict) or depth > 3:
            return None

        logic = str(group.get("logic", "AND")).upper()
        if logic not in {"AND", "OR"}:
            logic = "AND"

        clean_filters = []
        for f in group.get("filters", []):
            if not isinstance(f, dict):
                continue
            table = str(f.get("table", tables[0])).strip().upper()
            column = f.get("column")
            operator = f.get("operator", "equals")
            if table in tables and column in get_columns(table):
                clean_filters.append({
                    "table": table,
                    "column": column,
                    "operator": operator,
                    "value": f.get("value"),
                })

        clean_groups = []
        for child in group.get("groups", []):
            clean_child = sanitize_group(child, depth=depth + 1)
            if clean_child:
                clean_groups.append(clean_child)

        if not clean_filters and not clean_groups:
            return None

        return {
            "logic": logic,
            "filters": clean_filters[:12],
            "groups": clean_groups[:4],
        }

    for group in intent.get("filter_groups", []):
        clean_group = sanitize_group(group)
        if clean_group:
            sanitized["filter_groups"].append(clean_group)

    # group_by
    group_by = []
    for item in intent.get("group_by", []):
        table = str(item.get("table", tables[0])).strip().upper()
        column = item.get("column")
        if table in tables and column in get_columns(table):
            group_by.append({"table": table, "column": column})
    sanitized["group_by"] = group_by

    # order_by
    order_by = []
    for item in intent.get("order_by", []):
        table = str(item.get("table", tables[0])).strip().upper()
        column = item.get("column")
        direction = str(item.get("direction", "desc")).lower()
        if direction not in {"asc", "desc"}:
            direction = "desc"
        if table in tables and column in get_columns(table):
            order_by.append({"table": table, "column": column, "direction": direction})
    sanitized["order_by"] = order_by

    # aggregation
    agg = intent.get("aggregation")
    if agg and agg.get("function") in {"avg", "min", "max", "sum", "count"}:
        a_table = str(agg.get("table", tables[0])).strip().upper()
        a_col = agg.get("column")
        if a_table in tables and a_col in get_columns(a_table):
            sanitized["aggregation"] = {
                "function": agg["function"],
                "table": a_table,
                "column": a_col,
            }
        else:
            sanitized["aggregation"] = None
    else:
        sanitized["aggregation"] = None

    per_table_aggs = {}
    for table, agg in (intent.get("per_table_aggregations") or {}).items():
        table = str(table).strip().upper()
        if table not in tables or not isinstance(agg, dict):
            continue
        func = agg.get("function")
        column = agg.get("column")
        if func in {"avg", "min", "max", "sum", "count"} and column in get_columns(table):
            per_table_aggs[table] = {
                "function": func,
                "table": table,
                "column": column,
            }
    sanitized["per_table_aggregations"] = per_table_aggs

    sanitized["limit"] = _safe_limit(sanitized["limit"])

    if sanitized["query_mode"] not in {
        "list", "count", "count_distinct", "aggregate", "exists",
        "group_by", "top_n", "distinct_values", "latest_record"
    }:
        sanitized["query_mode"] = "list"

    return sanitized


def apply_export_limit(intent: Dict[str, Any], export_requested: bool = False) -> Dict[str, Any]:
    """
    Expand row-oriented SQL exports up to the configured export cap.

    DSS exports should not remove all limits because very large result sets can
    freeze Code Studio or produce unusable Excel files. Top-N and aggregate
    queries keep their business limit; only list-like result sets are expanded.
    """
    if not export_requested:
        return intent

    expanded = dict(intent)
    query_mode = expanded.get("query_mode", "list")
    if query_mode not in {"list", "distinct_values"}:
        return expanded

    current_limit = _safe_limit(expanded.get("limit", DEFAULT_LIMIT))
    export_limit = _safe_limit(EXPORT_SQL_MAX_ROWS, default=MAX_LIMIT)
    expanded["limit"] = max(current_limit, export_limit)
    expanded["export_expanded"] = True
    return expanded


# -----------------------------------------------------------------------------
# Public entrypoint
# -----------------------------------------------------------------------------
def build_sql_intent(question: str, llm=None) -> Dict[str, Any]:
    """
    Main public SQL intent builder.

    Strategy:
    1. Build a strong deterministic intent
    2. If LLM is available, ask it to refine
    3. Use a protected merge
    4. Sanitize everything
    """
    base_intent = _rule_based_intent(question)
    if not base_intent.get("filter_groups"):
        base_intent["filter_groups"] = _infer_filter_groups(
            question,
            base_intent.get("tables", []),
        )
    base_intent = _drop_filters_covered_by_groups(base_intent)

    if llm is None:
        return _sanitize_intent(base_intent)

    inferred = infer_tables_and_columns(question)
    candidate_tables = list(inferred.keys())[:3]
    schema_text = full_schema_prompt()

    prompt = f"""
{SQL_INTENT_SYSTEM_PROMPT}

Heuristic candidate tables:
{candidate_tables}

Heuristic candidate columns by table:
{inferred}

Deterministic draft intent:
{base_intent}

Complete data dictionary:
{schema_text}

User question:
{question}
"""

    try:
        response = llm.predict(prompt)
        data = extract_first_json_object(response)

        if not data:
            return _sanitize_intent(base_intent)

        # ---------------------------------------------------------------------
        # Protected merge
        # Keep deterministic analytical structure unless the LLM provides
        # clearly useful additions.
        # ---------------------------------------------------------------------
        merged = dict(base_intent)

        # safe scalar overrides
        for key in ["reason", "limit", "join_mode"]:
            if key in data and data.get(key) not in [None, "", []]:
                merged[key] = data[key]

        # safe structural enrichments
        if data.get("tables"):
            merged["tables"] = data["tables"]

        if data.get("columns"):
            merged["columns"] = data["columns"]

        if data.get("filters"):
            merged["filters"] = data["filters"]

        if data.get("filter_groups"):
            merged["filter_groups"] = data["filter_groups"]

        if data.get("order_by"):
            merged["order_by"] = data["order_by"]

        base_mode = base_intent.get("query_mode")
        data_mode = data.get("query_mode")

        # protect analytical intents
        if base_mode in {"group_by", "count_distinct", "aggregate", "top_n"}:
            merged["query_mode"] = base_mode

            if base_mode == "group_by":
                if base_intent.get("group_by"):
                    merged["group_by"] = base_intent["group_by"]
                if base_intent.get("aggregation"):
                    merged["aggregation"] = base_intent["aggregation"]

            elif base_mode == "count_distinct":
                merged["group_by"] = []
                merged["aggregation"] = None

            elif base_mode == "aggregate":
                if base_intent.get("aggregation"):
                    merged["aggregation"] = base_intent["aggregation"]

            elif base_mode == "top_n":
                if base_intent.get("order_by"):
                    merged["order_by"] = base_intent["order_by"]

        else:
            # non-analytical queries: allow mode override if present
            if data_mode:
                merged["query_mode"] = data_mode

            if "group_by" in data:
                merged["group_by"] = data.get("group_by", [])
            if "aggregation" in data:
                merged["aggregation"] = data.get("aggregation")

        merged = _drop_filters_covered_by_groups(merged)
        return _sanitize_intent(merged)

    except Exception:
        return _sanitize_intent(base_intent)
