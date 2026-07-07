"""
Registre central du schéma chargé depuis Excel.

Ce fichier lit un registre de schéma professionnel depuis un fichier Excel
au lieu de dictionnaires Python hardcodés.

Structure attendue du classeur :
- Overview
- Tables
- MD
- SO
- PO
- PIR
- Joins
- Table_Keywords
- Instructions

Important :
- La feuille "Tables" contient les en-têtes à la ligne 1
- Les feuilles "MD", "SO", "PO", "PIR" ont :
    ligne 1 = titre / description
    ligne 2 = en-têtes
    ligne 3+ = données
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Any, Iterable, Optional, Tuple
import re

import pandas as pd


# -----------------------------------------------------------------------------
# Emplacement du fichier
# -----------------------------------------------------------------------------
# Le fichier Excel est placé dans : project-lib-versioned/rag/assets/schema_registry.xlsx

SCHEMA_FILE = Path(__file__).resolve().parent / "assets" / "schema_registry.xlsx"


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def _slug(value: str) -> str:
    """
    Normalise une étiquette pour une correspondance robuste.
    Args:
        value: Valeur à normaliser

    Returns:
        Chaîne normalisée en minuscules sans caractères spéciaux
    """
    value = (value or "").strip().lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _split_pipe(value: Any) -> List[str]:
    """
    Divise les valeurs séparées par des pipes comme :
    a|b|c

    Args:
        value: Valeur à diviser

    Returns:
        Liste des valeurs séparées, nettoyées
    """
    if value is None:
        return []
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return []
    return [v.strip() for v in text.split("|") if v.strip()]


def _to_bool(value: Any) -> bool:
    """
    Convertit les valeurs Excel-like en booléen.

    Args:
        value: Valeur à convertir

    Returns:
        Booléen équivalent
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False

    text = str(value).strip().lower()
    return text in {"1", "true", "yes", "y", "oui"}


def _normalize_column_type(value: Any) -> str:
    """
    Normalise les types de colonnes.

    Args:
        value: Type de colonne brut

    Returns:
        Type normalisé : "number", "date", ou "text"
    """
    text = str(value).strip().lower() if value is not None else "text"
    if text in {"number", "numeric", "float", "int", "integer"}:
        return "number"
    if text in {"date", "datetime", "timestamp"}:
        return "date"
    return "text"


def _default_synonyms(column: str) -> List[str]:
    """
    Construit des synonymes par défaut à partir du nom de colonne si la cellule Excel est vide.

    Args:
        column: Nom de la colonne

    Returns:
        Liste des synonymes générés
    """
    base = _slug(column)
    variants = {base}

    variants.add(base.replace(" eur", " euro"))
    variants.add(base.replace(" parsed", " date"))
    variants.add(base.replace(" cleaned", " cleaned"))

    if "mastercode" in base or "master code" in base:
        variants.update({"master code", "master reference", "master part reference", "ref", "réf", "reference", "référence", "part", "article", "pièce"})
    if "partnumber" in base or "part number" in base:
        variants.update({"part number", "partnumber", "local pn", "pn", "alias", " supplier part number", "numéro de pièce"})
    if "price" in base:
        variants.update({"line item", "price", "cost", "amount", "value", "prix", "coût"})
    if "date" in base:
        variants.update({"date", "day"})

    return sorted(v for v in variants if v)


# -----------------------------------------------------------------------------
# Chargement Excel
# -----------------------------------------------------------------------------
def _read_excel(file_path: Path, sheet_name: str, header_row: int = 0) -> pd.DataFrame:
    """
    Lit une feuille Excel.

    Args:
        file_path: Chemin du fichier Excel
        sheet_name: Nom de la feuille
        header_row: Ligne des en-têtes (indexation pandas : 0 = ligne 1 dans Excel)

    Returns:
        DataFrame pandas
    """
    return pd.read_excel(file_path, sheet_name=sheet_name, header=header_row).fillna("")


def _load_schema_from_excel(file_path: Path) -> Dict[str, Any]:
    """
    Charge le schéma complet depuis le fichier Excel.

    Args:
        file_path: Chemin du fichier Excel du schéma

    Returns:
        Dictionnaire avec registry, join_graph, et table_keywords

    Raises:
        FileNotFoundError: Si le fichier n'existe pas
        ValueError: Si des feuilles requises sont manquantes
    """
    if not file_path.exists():
        raise FileNotFoundError(
            f"Schema registry Excel file not found: {file_path}\n"
            "Make sure the file exists at rag/assets/schema_registry.xlsx"
        )

    xls = pd.ExcelFile(file_path)

    required_sheets = {
        "Tables", "MD", "SO", "PO", "PIR", "Joins", "Table_Keywords"
    }
    missing = required_sheets - set(xls.sheet_names)
    if missing:
        raise ValueError(f"Missing required sheets in schema registry Excel: {sorted(missing)}")

    # Feuille Tables : en-têtes à la ligne 1
    df_tables = _read_excel(file_path, "Tables", header_row=0)

    # Feuilles de colonnes : ligne 1 = titre, ligne 2 = en-têtes
    df_md = _read_excel(file_path, "MD", header_row=1)
    df_so = _read_excel(file_path, "SO", header_row=1)
    df_po = _read_excel(file_path, "PO", header_row=1)
    df_pir = _read_excel(file_path, "PIR", header_row=1)

    # Feuilles techniques : en-têtes à la ligne 1
    df_joins = _read_excel(file_path, "Joins", header_row=0)
    df_keywords = _read_excel(file_path, "Table_Keywords", header_row=0)

    registry: Dict[str, Dict[str, Any]] = {}
    join_graph: List[Dict[str, str]] = []
    table_keywords: Dict[str, List[str]] = {}

    # -------------------------------------------------------------------------
    # Construction des tables
    # -------------------------------------------------------------------------
    required_table_cols = {
        "table_alias", "dataset", "physical_table",
        "business_description", "main_identifiers", "default_select"
    }
    missing_table_cols = required_table_cols - set(df_tables.columns)
    if missing_table_cols:
        raise ValueError(f"Missing columns in sheet 'Tables': {sorted(missing_table_cols)}")

    for _, row in df_tables.iterrows():
        table_alias = str(row["table_alias"]).strip()
        if not table_alias:
            continue

        registry[table_alias] = {
            "dataset": str(row["dataset"]).strip(),
            "physical_table": str(row["physical_table"]).strip(),
            "business_description": str(row["business_description"]).strip(),
            "main_identifiers": _split_pipe(row["main_identifiers"]),
            "default_select": _split_pipe(row["default_select"]),
            "columns": {}
        }

    # -------------------------------------------------------------------------
    # Construction des colonnes depuis MD / SO / PO / PIR
    # -------------------------------------------------------------------------
    sheet_to_table = {
        "MD": df_md,
        "SO": df_so,
        "PO": df_po,
        "PIR": df_pir,
    }

    required_column_cols = {
        "column_name", "type", "description", "synonyms",
        "is_identifier", "is_default_select"
    }

    for table_alias, df_cols in sheet_to_table.items():
        if table_alias not in registry:
            raise ValueError(f"Table alias '{table_alias}' exists as sheet but not in 'Tables' sheet")

        missing_col_cols = required_column_cols - set(df_cols.columns)
        if missing_col_cols:
            raise ValueError(
                f"Missing columns in sheet '{table_alias}': {sorted(missing_col_cols)}"
            )

        for _, row in df_cols.iterrows():
            column_name = str(row["column_name"]).strip()
            if not column_name:
                continue

            synonyms = _split_pipe(row["synonyms"])
            if not synonyms:
                synonyms = _default_synonyms(column_name)

            registry[table_alias]["columns"][column_name] = {
                "type": _normalize_column_type(row["type"]),
                "description": str(row["description"]).strip(),
                "synonyms": synonyms,
                "is_identifier": _to_bool(row["is_identifier"]),
                "is_default_select": _to_bool(row["is_default_select"]),
                "notes": str(row["notes"]).strip() if "notes" in df_cols.columns else "",
            }

        # Si default_select est vide dans Tables, l'inférer depuis les flags par colonne
        if not registry[table_alias]["default_select"]:
            inferred_default_select = [
                col_name
                for col_name, meta in registry[table_alias]["columns"].items()
                if meta.get("is_default_select", False)
            ]
            registry[table_alias]["default_select"] = inferred_default_select

    # -------------------------------------------------------------------------
    # Construction du graphe de jointures
    # -------------------------------------------------------------------------
    required_join_cols = {"left_table", "left_column", "right_table", "right_column"}
    missing_join_cols = required_join_cols - set(df_joins.columns)
    if missing_join_cols:
        raise ValueError(f"Missing columns in sheet 'Joins': {sorted(missing_join_cols)}")

    for _, row in df_joins.iterrows():
        left_table = str(row["left_table"]).strip().upper()
        left_column = str(row["left_column"]).strip()
        right_table = str(row["right_table"]).strip().upper()
        right_column = str(row["right_column"]).strip()

        if not left_table or not left_column or not right_table or not right_column:
            continue

        join_graph.append({
            "left_table": left_table,
            "left_column": left_column,
            "right_table": right_table,
            "right_column": right_column,
        })

    # -------------------------------------------------------------------------
    # Construction des mots-clés de table
    # -------------------------------------------------------------------------
    required_keyword_cols = {"table_alias", "keyword"}
    missing_keyword_cols = required_keyword_cols - set(df_keywords.columns)
    if missing_keyword_cols:
        raise ValueError(
            f"Missing columns in sheet 'Table_Keywords': {sorted(missing_keyword_cols)}"
        )

    for _, row in df_keywords.iterrows():
        table_alias = str(row["table_alias"]).strip().upper()
        keyword = str(row["keyword"]).strip()

        if not table_alias or not keyword:
            continue

        table_keywords.setdefault(table_alias, []).append(keyword)

    return {
        "registry": registry,
        "join_graph": join_graph,
        "table_keywords": table_keywords,
    }


# -----------------------------------------------------------------------------
# Objets globaux chargés
# -----------------------------------------------------------------------------
_SCHEMA_LOAD_ERROR: Optional[str] = None
try:
    _SCHEMA_DATA = _load_schema_from_excel(SCHEMA_FILE)
except Exception as _exc:
    _SCHEMA_LOAD_ERROR = (
        f"Cannot load schema registry from '{SCHEMA_FILE}': {_exc}. "
        "Make sure the file exists and is a valid Excel workbook."
    )
    _SCHEMA_DATA = {"registry": {}, "join_graph": [], "table_keywords": {}}

SCHEMA_REGISTRY: Dict[str, Dict[str, Any]] = _SCHEMA_DATA["registry"]
JOIN_GRAPH: List[Dict[str, str]] = _SCHEMA_DATA["join_graph"]
TABLE_KEYWORDS: Dict[str, List[str]] = _SCHEMA_DATA["table_keywords"]

ALLOWED_OPERATORS = {
    "equals", "not_equals", "contains", "in",
    "gt", "gte", "lt", "lte",
    "between", "between_years",
    "last_n_days", "last_n_months", "last_n_years",
    "is_null", "not_null",
}
ALLOWED_QUERY_MODES = {
    "list", "count", "count_distinct", "aggregate", "exists",
    "group_by", "top_n", "distinct_values", "latest_record"
}
ALLOWED_AGGREGATIONS = {"avg", "min", "max", "sum"}


# -----------------------------------------------------------------------------
# Fonctions helper publiques
# -----------------------------------------------------------------------------
def get_tables() -> List[str]:
    """
    Retourne la liste de toutes les tables disponibles.

    Returns:
        Liste des alias de tables
    """
    return list(SCHEMA_REGISTRY.keys())


def get_table_info(table: str) -> Dict[str, Any]:
    """
    Retourne les informations complètes d'une table.

    Args:
        table: Alias de la table

    Returns:
        Dictionnaire avec dataset, physical_table, description, etc.
    """
    return SCHEMA_REGISTRY[table]


def get_columns(table: str) -> List[str]:
    """
    Retourne la liste des colonnes d'une table.

    Args:
        table: Alias de la table

    Returns:
        Liste des noms de colonnes
    """
    return list(SCHEMA_REGISTRY[table]["columns"].keys())


def get_column_info(table: str, column: str) -> Dict[str, Any]:
    """
    Retourne les informations d'une colonne spécifique.

    Args:
        table: Alias de la table
        column: Nom de la colonne

    Returns:
        Dictionnaire avec type, description, synonymes, etc.
    """
    return SCHEMA_REGISTRY[table]["columns"][column]


def is_date_column(table: str, column: str) -> bool:
    """
    Vérifie si une colonne est de type date.

    Args:
        table: Alias de la table
        column: Nom de la colonne

    Returns:
        True si la colonne est de type date
    """
    return get_column_info(table, column).get("type") == "date"


def is_numeric_column(table: str, column: str) -> bool:
    """
    Vérifie si une colonne est de type numérique.

    Args:
        table: Alias de la table
        column: Nom de la colonne

    Returns:
        True si la colonne est de type number
    """
    return get_column_info(table, column).get("type") == "number"


def table_summary_lines(table: str) -> List[str]:
    """
    Génère un résumé textuel d'une table pour les prompts LLM.

    Args:
        table: Alias de la table

    Returns:
        Liste de lignes de résumé formatées
    """
    info = get_table_info(table)
    lines = [
        f"Table {table}",
        f"- dataset: {info['dataset']}",
        f"- physical_table: {info['physical_table']}",
        f"- description: {info['business_description']}",
        f"- default_select: {', '.join(info['default_select'])}",
        "- columns:"
    ]
    for col, meta in info["columns"].items():
        syn = ", ".join(meta.get("synonyms", [])[:8])
        lines.append(
            f"  - {col} [{meta.get('type', 'text')}]: "
            f"{meta.get('description', '')} | synonyms: {syn}"
        )
    return lines


def full_schema_prompt() -> str:
    """
    Produit un bloc de prompt compact pour le routage / text-to-SQL LLM.

    Returns:
        Chaîne complète du schéma formatée pour les prompts
    """
    chunks: List[str] = []

    for table in get_tables():
        chunks.extend(table_summary_lines(table))
        chunks.append("")

    chunks.append("Join graph:")
    for edge in JOIN_GRAPH:
        chunks.append(
            f"- {edge['left_table']}.{edge['left_column']} = "
            f"{edge['right_table']}.{edge['right_column']}"
        )

    chunks.append("")
    chunks.append(f"Allowed query modes: {', '.join(sorted(ALLOWED_QUERY_MODES))}")
    chunks.append(f"Allowed aggregations: {', '.join(sorted(ALLOWED_AGGREGATIONS))}")
    chunks.append(f"Allowed operators: {', '.join(sorted(ALLOWED_OPERATORS))}")
    return "\n".join(chunks)


def _iter_column_aliases() -> Iterable[Tuple[str, str, str]]:
    """
    Itère sur tous les alias de colonnes (noms, synonymes, descriptions).

    Yields:
        Tuple (table, column, alias_slug)
    """
    for table, t_meta in SCHEMA_REGISTRY.items():
        for column, c_meta in t_meta["columns"].items():
            yield table, column, _slug(column)

            for syn in c_meta.get("synonyms", []):
                yield table, column, _slug(syn)

            if c_meta.get("description"):
                yield table, column, _slug(c_meta["description"])


def infer_tables_and_columns(question: str, max_columns_per_table: int = 10) -> Dict[str, List[str]]:
    """
    Inférence légère sémantique :
    - fait correspondre la question aux mots-clés de table et synonymes de colonnes
    - retourne les tables et colonnes probables

    Args:
        question: Question utilisateur
        max_columns_per_table: Nombre maximum de colonnes par table

    Returns:
        Dictionnaire table -> liste de colonnes pertinentes
    """
    q = _slug(question)
    table_scores: Dict[str, int] = {t: 0 for t in SCHEMA_REGISTRY}
    column_scores: Dict[Tuple[str, str], int] = {}

    # Mots-clés de table
    for table, keywords in TABLE_KEYWORDS.items():
        for kw in keywords:
            if _slug(kw) in q:
                table_scores[table] += 3

    # Noms de colonnes / synonymes / descriptions
    for table, column, alias in _iter_column_aliases():
        if alias and alias in q:
            table_scores[table] += 2
            column_scores[(table, column)] = column_scores.get((table, column), 0) + 3

    # Fallback pour le vocabulaire de référence générique
    if "master code" in q or "référence" in q or "reference" in q:
        for t in SCHEMA_REGISTRY:
            if "MasterCode_cleaned" in SCHEMA_REGISTRY[t]["columns"]:
                table_scores[t] += 1
                column_scores[(t, "MasterCode_cleaned")] = (
                    column_scores.get((t, "MasterCode_cleaned"), 0) + 2
                )

    ordered_tables = [
        t for t, score in sorted(table_scores.items(), key=lambda x: x[1], reverse=True)
        if score > 0
    ]

    if not ordered_tables:
        # Table de fallback par défaut
        ordered_tables = [next(iter(SCHEMA_REGISTRY.keys()))]

    result: Dict[str, List[str]] = {}

    for table in ordered_tables:
        cols = [
            c
            for (t, c), score in sorted(column_scores.items(), key=lambda x: x[1], reverse=True)
            if t == table and score > 0
        ]

        if not cols:
            cols = list(SCHEMA_REGISTRY[table]["default_select"])

        result[table] = cols[:max_columns_per_table]

    return result


def find_join_path(tables: List[str]) -> List[Dict[str, str]]:
    """
    Retourne un chemin de jointure simple si toutes les tables demandées peuvent être connectées.

    Args:
        tables: Liste des alias de tables à connecter

    Returns:
        Liste des arêtes de jointure, ou liste vide si impossible
    """
    if len(tables) <= 1:
        return []

    tables = list(dict.fromkeys(tables))
    remaining = set(tables[1:])
    connected = {tables[0]}
    path: List[Dict[str, str]] = []

    while remaining:
        progress = False

        for edge in JOIN_GRAPH:
            lt, rt = edge["left_table"], edge["right_table"]

            if lt in connected and rt in remaining:
                path.append(edge)
                connected.add(rt)
                remaining.remove(rt)
                progress = True
                break

            if rt in connected and lt in remaining:
                path.append({
                    "left_table": rt,
                    "left_column": edge["right_column"],
                    "right_table": lt,
                    "right_column": edge["left_column"],
                })
                connected.add(lt)
                remaining.remove(lt)
                progress = True
                break

        if not progress:
            return []

    return path
