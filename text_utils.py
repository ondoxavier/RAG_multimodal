"""
Text helpers shared by routing, Knowledge Bank retrieval, confidence scoring,
and DSS dataset persistence.

The pure text functions in this module intentionally do not require Dataiku.
Dataiku and Streamlit are imported lazily only inside DSS persistence helpers so
the SQL/routing core can be tested outside Code Studio.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Dict, List, Tuple

import pandas as pd

from .config import PROMPTS_DATASET


_STOPWORDS = {
    "le", "la", "les", "un", "une", "des", "de", "du", "d", "et", "ou", "mais",
    "donc", "or", "ni", "car", "a", "à", "au", "aux", "en", "dans", "sur",
    "pour", "par", "avec", "sans", "ce", "cet", "cette", "ces", "the", "an",
    "and", "or", "but", "to", "of", "in", "on", "for", "with", "without", "is", "are",
    "what", "which", "how", "many", "quel", "quelle", "quels", "quelles", "combien",
}


def strip_accents(text: str) -> str:
    """
    Remove accents while keeping the original characters otherwise intact.
    This makes French matching robust for keywords such as référence/reference.
    """
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize_text(text: str) -> str:
    """Normalize text for lightweight matching."""
    cleaned = strip_accents(text or "").strip().lower()
    return re.sub(r"\s+", " ", cleaned)


def tokenize(text: str) -> List[str]:
    """Tokenize text into meaningful words, excluding stopwords."""
    text = normalize_text(text)
    tokens = re.findall(r"[a-zA-Z0-9_]+", text)
    return [t for t in tokens if len(t) >= 2 and t not in _STOPWORDS]


def keyword_score(query: str, doc_text: str) -> float:
    """Return a small lexical relevance score in the [0, 1] range."""
    q = set(tokenize(query))
    if not q:
        return 0.0
    d = set(tokenize(doc_text))
    return len(q.intersection(d)) / float(max(len(q), 1))


def confidence_from_docs(query: str, docs) -> Tuple[str, float, int]:
    """Estimate document relevance from lexical overlap."""
    if not docs:
        return ("LOW", 0.0, 0)

    scores = [keyword_score(query, getattr(d, "page_content", str(d))) for d in docs]
    best = max(scores) if scores else 0.0
    avg = sum(scores) / float(len(scores)) if scores else 0.0

    if best >= 0.35 or avg >= 0.25:
        return ("GOOD", round(best, 2), len(docs))
    if best >= 0.18 or avg >= 0.12:
        return ("MID", round(best, 2), len(docs))
    return ("LOW", round(best, 2), len(docs))


def compact_df_preview(df, max_rows: int = 10) -> str:
    """Create a compact JSON preview of a DataFrame."""
    if df is None:
        return ""
    if df.empty:
        return "No rows found."
    preview = df.head(max_rows).fillna("").astype(str).to_dict("records")
    return json.dumps(preview, indent=2, ensure_ascii=False)


def safe_json_loads(text: str, default: Any = None) -> Any:
    """Parse JSON safely with a default fallback."""
    try:
        return json.loads(text)
    except Exception:
        return default


def extract_first_json_object(text: str) -> Dict[str, Any]:
    """Extract the first complete JSON object from an LLM response."""
    text = (text or "").strip()
    if not text:
        return {}

    start = text.find("{")
    if start < 0:
        return {}

    depth = 0
    in_string = False
    escape = False

    for idx in range(start, len(text)):
        ch = text[idx]

        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = text[start:idx + 1]
                try:
                    return json.loads(chunk)
                except Exception:
                    return {}
    return {}


def _streamlit_error(message: str) -> None:
    """Show an error in Streamlit when available, otherwise stay silent."""
    try:
        import streamlit as st

        st.error(message)
    except Exception:
        pass


def load_prompts_from_dss():
    """Load the prompt library from the configured Dataiku dataset."""
    try:
        import dataiku

        ds = dataiku.Dataset(PROMPTS_DATASET)
        return ds.get_dataframe().to_dict("records")
    except Exception:
        return []


def save_prompts_to_dss(prompt_list):
    """Persist the prompt library to the configured Dataiku dataset."""
    if not prompt_list:
        # Guard: never overwrite the dataset with an empty list — this would
        # silently erase all saved prompts if called with an uninitialized list.
        return True
    try:
        import dataiku

        ds = dataiku.Dataset(PROMPTS_DATASET)
        ds.write_with_schema(pd.DataFrame(prompt_list))
        return True
    except Exception as exc:
        _streamlit_error(f"Prompt library save failed: {exc}")
        return False


def _append_to_dataset(dataset_name: str, new_rows: List[Dict[str, Any]]) -> bool:
    """
    Append rows to a DSS dataset by reloading and rewriting it.
    This is appropriate for small operational datasets such as feedbacks.
    """
    try:
        import dataiku

        ds = dataiku.Dataset(dataset_name)

        try:
            existing = ds.get_dataframe()
        except Exception:
            existing = pd.DataFrame()

        new_df = pd.DataFrame(new_rows)
        if existing is None or existing.empty:
            final_df = new_df
        else:
            final_df = pd.concat([existing, new_df], ignore_index=True)

        ds.write_with_schema(final_df)
        return True

    except Exception as exc:
        _streamlit_error(f"Unable to save rows into DSS dataset '{dataset_name}': {exc}")
        return False


def save_feedbacks(feedbacks_list: List[Dict[str, Any]]) -> bool:
    """Save user feedback rows into the DSS feedbacks dataset."""
    from .config import FEEDBACKS_DATASET
    return _append_to_dataset(FEEDBACKS_DATASET, feedbacks_list)
