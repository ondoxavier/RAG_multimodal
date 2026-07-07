"""
Streamlit UI for DSS14 / Code Studio.

Fonctionnalités principales :
- Chat RAG hybride PostgreSQL + Knowledge Bank
- Historique multi-conversations en session
- Création d'un nouveau chat
- Sélection et lancement automatique d'un prompt
- Exécution de tous les prompts d'un profil depuis la bibliothèque
- Feedback utilisateur
- Affichage des sources SQL / KB
- Export Excel
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from typing import Optional
import pandas as pd
import streamlit as st

from .config import (
    APP_TITLE,
    APP_SUBTITLE,
    DEFAULT_LLM_ID,
    DEFAULT_TOP_K,
    LLM_OPTIONS,
    ROUTE_LABELS,
    UPLOAD_ALLOWED_EXTENSIONS,
)
from .styles import inject_css, hr
from .memory_store import (
    init_memory,
    clear_memory,
    get_memory,
    set_memory,
    rebuild_memory_from_messages,
    memory_preview,
)
from .kb_retriever import index_uploaded_files_with_report
from .orchestrator import RAGOrchestrator
from .exports import export_chat_to_excel

from .text_utils import (
    load_prompts_from_dss,
    save_prompts_to_dss,
    confidence_from_docs,
    save_feedbacks,
)


# -----------------------------------------------------------------------------
# General helpers
# -----------------------------------------------------------------------------
def _safe_rerun():
    """Compatible rerun for several Streamlit versions."""
    if hasattr(st, "rerun"):
        st.rerun()
    elif hasattr(st, "experimental_rerun"):
        st.experimental_rerun()


def _safe_container(**kwargs):
    """Streamlit container compatible with older DSS Code Studio versions."""
    try:
        return st.container(**kwargs)
    except TypeError:
        return st.container()


def _set_ui_notice(message: str, level: str = "info") -> None:
    """Store a short UI notice that will be shown on the next render."""
    st.session_state.ui_notice = {"message": message, "level": level}


def _render_ui_notice() -> None:
    """Render and clear one short UI notice."""
    notice = st.session_state.get("ui_notice")
    if not notice:
        return

    message = notice.get("message", "")
    level = notice.get("level", "info")
    if level == "warning":
        st.warning(message)
    elif level == "error":
        st.error(message)
    elif level == "success":
        st.success(message)
    else:
        st.info(message)
    st.session_state.ui_notice = None


def _now_id() -> str:
    """Unique-ish ID for conversations."""
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _now_str() -> str:
    """Human-readable timestamp."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# -----------------------------------------------------------------------------
# Persistent conversation history
# -----------------------------------------------------------------------------
def _conversation_history_path() -> Path:
    """Return the local JSON file used to keep chat history consultable."""
    configured = os.environ.get("RAG_CONVERSATION_HISTORY_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parent / ".conversation_history.json"


def _new_conversation_payload(conv_id: Optional[str] = None) -> dict:
    """Create a serializable empty conversation payload."""
    conv_id = conv_id or _now_id()
    return {
        "id": conv_id,
        "title": "New chat",
        "created_at": _now_str(),
        "updated_at": _now_str(),
        "messages": [],
        "memory": [],
        "upload_reports": [],
        "upload_session_id": f"upload_{conv_id}",
        "last_result": None,
    }


def _serializable_conversation(conv: dict) -> dict:
    """
    Keep only JSON-safe conversation fields.

    SQL DataFrames, LangChain Documents and Excel bytes in last_result are not
    persisted; messages and memory remain consultable after reload.
    """
    return {
        "id": conv.get("id"),
        "title": conv.get("title") or "New chat",
        "created_at": conv.get("created_at") or _now_str(),
        "updated_at": conv.get("updated_at") or _now_str(),
        "messages": list(conv.get("messages", [])),
        "memory": list(conv.get("memory", [])),
        "upload_reports": list(conv.get("upload_reports", [])),
        "upload_session_id": conv.get("upload_session_id") or f"upload_{conv.get('id')}",
        "last_result": None,
    }


def _load_conversation_history() -> tuple[dict, Optional[str]]:
    """Load persisted conversations from disk."""
    path = _conversation_history_path()
    if not path.exists():
        return {}, None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}, None

    raw_conversations = payload.get("conversations", {})
    if not isinstance(raw_conversations, dict):
        return {}, None

    conversations = {}
    for conv_id, conv in raw_conversations.items():
        if not isinstance(conv, dict):
            continue
        current_id = str(conv.get("id") or conv_id)
        clean = _serializable_conversation({**conv, "id": current_id})
        if "memory" not in conv:
            clean["memory"] = rebuild_memory_from_messages(clean.get("messages", []))
        conversations[current_id] = clean

    active_id = payload.get("active_conversation_id")
    if active_id not in conversations:
        active_id = None
    return conversations, active_id


def _save_conversation_history() -> None:
    """Persist all conversations so the sidebar history survives reruns/restarts."""
    conversations = {
        conv_id: _serializable_conversation(conv)
        for conv_id, conv in st.session_state.get("conversations", {}).items()
    }
    if not conversations:
        return

    payload = {
        "active_conversation_id": st.session_state.get("active_conversation_id"),
        "saved_at": _now_str(),
        "conversations": conversations,
    }

    path = _conversation_history_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(path)
    except Exception:
        # History persistence must not break the assistant itself.
        pass


# -----------------------------------------------------------------------------
# Session initialization
# -----------------------------------------------------------------------------
def _init_state():
    """Initialise all session variables used by the UI."""

    if "conversations" not in st.session_state:
        saved_conversations, saved_active_id = _load_conversation_history()
        if saved_conversations:
            st.session_state.conversations = saved_conversations
            st.session_state.active_conversation_id = (
                saved_active_id
                or sorted(
                    saved_conversations.values(),
                    key=lambda x: x.get("updated_at", ""),
                    reverse=True,
                )[0]["id"]
            )
        else:
            first_id = _now_id()
            st.session_state.conversations = {
                first_id: _new_conversation_payload(first_id)
            }
            st.session_state.active_conversation_id = first_id

    if "active_conversation_id" not in st.session_state:
        first_id = _now_id()
        st.session_state.active_conversation_id = first_id
        st.session_state.conversations[first_id] = _new_conversation_payload(first_id)

    current = _current_conversation()

    if "messages" not in st.session_state:
        st.session_state.messages = current.get("messages", [])

    if "last_result" not in st.session_state:
        st.session_state.last_result = current.get("last_result")

    if "query_value" not in st.session_state:
        st.session_state.query_value = ""

    if "active_prompt" not in st.session_state:
        st.session_state.active_prompt = None

    if "user_profile" not in st.session_state:
        st.session_state.user_profile = None

    if "show_library" not in st.session_state:
        st.session_state.show_library = False

    if "show_about" not in st.session_state:
        st.session_state.show_about = False

    if "show_admin" not in st.session_state:
        st.session_state.show_admin = False

    if "selected_top_k" not in st.session_state:
        st.session_state.selected_top_k = DEFAULT_TOP_K

    if "selected_llm_id" not in st.session_state:
        st.session_state.selected_llm_id = DEFAULT_LLM_ID

    if st.session_state.selected_llm_id not in LLM_OPTIONS:
        st.session_state.selected_llm_id = DEFAULT_LLM_ID

    if "prompt_list" not in st.session_state:
        saved_prompts = load_prompts_from_dss()
        st.session_state.prompt_list = saved_prompts if saved_prompts else []

    if "pending_query" not in st.session_state:
        st.session_state.pending_query = None

    if "pending_queries" not in st.session_state:
        st.session_state.pending_queries = []

    if "last_selected_prompt_value" not in st.session_state:
        st.session_state.last_selected_prompt_value = "Choose..."

    if "upload_session_id" not in st.session_state:
        st.session_state.upload_session_id = (
            current.get("upload_session_id")
            or f"upload_{st.session_state.active_conversation_id}"
        )

    if "upload_reports" not in st.session_state:
        st.session_state.upload_reports = list(current.get("upload_reports", []))

    if "focus_recent_uploads" not in st.session_state:
        st.session_state.focus_recent_uploads = False

    if "ui_notice" not in st.session_state:
        st.session_state.ui_notice = None

    init_memory()
    current = _current_conversation()
    if "memory" not in current:
        current["memory"] = rebuild_memory_from_messages(current.get("messages", []))
    if "upload_reports" not in current:
        current["upload_reports"] = []
    if "upload_session_id" not in current:
        current["upload_session_id"] = st.session_state.upload_session_id
    if not get_memory() and current.get("memory"):
        set_memory(current["memory"])


# -----------------------------------------------------------------------------
# Conversation management
# -----------------------------------------------------------------------------
def _current_conversation() -> dict:
    """Return the active conversation object, with fallback if the ID is stale."""
    conv_id = st.session_state.active_conversation_id
    conv = st.session_state.conversations.get(conv_id)
    if conv is None:
        # ID was deleted: activate the most recent available conversation
        if st.session_state.conversations:
            conv = sorted(
                st.session_state.conversations.values(),
                key=lambda x: x.get("updated_at", ""),
                reverse=True,
            )[0]
            st.session_state.active_conversation_id = conv["id"]
        else:
            new_id = _now_id()
            conv = _new_conversation_payload(new_id)
            st.session_state.conversations[new_id] = conv
            st.session_state.active_conversation_id = new_id
    return conv


def _sync_current_conversation():
    """Persist current chat state into the active conversation object."""
    conv = _current_conversation()
    conv["messages"] = list(st.session_state.get("messages", []))
    conv["memory"] = list(get_memory())
    conv["upload_reports"] = list(st.session_state.get("upload_reports", []))
    conv["upload_session_id"] = st.session_state.get("upload_session_id")
    conv["last_result"] = st.session_state.get("last_result")
    conv["updated_at"] = _now_str()

    # Auto-title using first user question
    for msg in conv["messages"]:
        if msg.get("role") == "user":
            title = msg.get("content", "New chat").strip()
            conv["title"] = title[:45] if title else "New chat"
            break

    _save_conversation_history()


def _load_conversation(conv_id: str):
    """Load a previous conversation into the UI."""
    conv = st.session_state.conversations.get(conv_id)
    if not conv:
        return

    _sync_current_conversation()

    st.session_state.active_conversation_id = conv_id
    st.session_state.messages = list(conv.get("messages", []))
    st.session_state.last_result = conv.get("last_result")
    st.session_state.upload_reports = list(conv.get("upload_reports", []))
    st.session_state.upload_session_id = conv.get("upload_session_id") or f"upload_{conv_id}"
    st.session_state.pending_query = None
    st.session_state.pending_queries = []

    memory = conv.get("memory")
    if memory is None:
        memory = rebuild_memory_from_messages(st.session_state.messages)
        conv["memory"] = memory
    set_memory(memory)
    _save_conversation_history()
    _safe_rerun()


def _new_conversation():
    """Create a new empty chat while keeping existing conversations."""
    _sync_current_conversation()

    _start_new_conversation_without_sync()
    _safe_rerun()


def _start_new_conversation_without_sync():
    """Create and activate a new empty chat without reading the current one."""
    conv_id = _now_id()
    st.session_state.conversations[conv_id] = _new_conversation_payload(conv_id)
    upload_session_id = st.session_state.conversations[conv_id]["upload_session_id"]

    st.session_state.active_conversation_id = conv_id
    st.session_state.messages = []
    st.session_state.last_result = None
    st.session_state.upload_reports = []
    st.session_state.upload_session_id = upload_session_id
    st.session_state.pending_query = None
    st.session_state.pending_queries = []

    clear_memory()
    _save_conversation_history()


def _delete_conversation(conv_id: str):
    """Delete a conversation. If it is active, switch to a new chat."""
    if conv_id not in st.session_state.conversations:
        return

    if len(st.session_state.conversations) <= 1:
        _set_ui_notice(
            "At least one conversation must remain. Create a new chat before deleting this one, or use Clear current chat.",
            level="warning",
        )
        _safe_rerun()
        return

    del st.session_state.conversations[conv_id]

    if not st.session_state.conversations:
        _start_new_conversation_without_sync()
        _safe_rerun()
        return

    if st.session_state.active_conversation_id == conv_id:
        newest = sorted(
            st.session_state.conversations.values(),
            key=lambda x: x.get("updated_at", ""),
            reverse=True,
        )[0]
        st.session_state.active_conversation_id = newest["id"]
        st.session_state.messages = list(newest.get("messages", []))
        st.session_state.last_result = newest.get("last_result")
        st.session_state.upload_reports = list(newest.get("upload_reports", []))
        st.session_state.upload_session_id = newest.get("upload_session_id") or f"upload_{newest['id']}"
        memory = newest.get("memory")
        if memory is None:
            memory = rebuild_memory_from_messages(st.session_state.messages)
            newest["memory"] = memory
        set_memory(memory)

    _save_conversation_history()
    _safe_rerun()


# -----------------------------------------------------------------------------
# Chat helpers
# -----------------------------------------------------------------------------
def _append_message(role: str, content: str):
    """Append message to current chat and sync conversation history."""
    st.session_state.messages.append(
        {
            "role": role,
            "content": content,
            "ts": _now_str(),
        }
    )
    _sync_current_conversation()


def _get_last_user_question() -> str:
    """Return last user question from current chat."""
    for message in reversed(st.session_state.messages):
        if message.get("role") == "user":
            return message.get("content", "")
    return ""


def _get_last_assistant_answer() -> str:
    """Return last assistant answer from current chat."""
    for message in reversed(st.session_state.messages):
        if message.get("role") == "assistant":
            return message.get("content", "")
    return ""


def _result_sources_payload():
    """Prepare sources payload for chat export."""
    result = st.session_state.get("last_result") or {}
    last_sources = []

    for doc in result.get("sql_result", {}).get("documents", []):
        metadata = getattr(doc, "metadata", {}) or {}
        last_sources.append(
            {
                "source_type": "sql",
                "table": metadata.get("table"),
                "source": metadata.get("source"),
                "content": str(getattr(doc, "page_content", ""))[:2000],
            }
        )

    for doc in result.get("kb_docs", []):
        metadata = getattr(doc, "metadata", {}) or {}
        last_sources.append(
            {
                "source_type": "kb",
                "table": "",
                "source": metadata.get("source") or metadata.get("file"),
                "content": str(getattr(doc, "page_content", ""))[:2000],
            }
        )

    return last_sources


def _build_answer(query: str, result: dict) -> str:
    """Build final answer displayed in the chat."""
    route_key = result.get("route_info", {}).get("route", "hybrid")
    source_label = {
        "sql": "Source used: PostgreSQL business data.",
        "document": "Source used: Knowledge Bank documents.",
        "hybrid": "Sources used: PostgreSQL business data and Knowledge Bank documents.",
        "forbidden": "This request is blocked because the application is read-only.",
    }.get(route_key, "Source used: assistant context.")

    return f"{source_label}\n\n{result['answer']}"


def _numeric_columns(df: pd.DataFrame) -> list[str]:
    """Detect columns that can be interpreted as numeric for charts/KPIs."""
    numeric = []
    for column in df.columns:
        series = pd.to_numeric(df[column], errors="coerce")
        if series.notna().sum() > 0 and series.nunique(dropna=True) > 0:
            numeric.append(column)
    return numeric


def _date_columns(df: pd.DataFrame) -> list[str]:
    """Detect likely date columns that can support time-series charts."""
    dates = []
    for column in df.columns:
        if "date" in str(column).lower() or "year" in str(column).lower():
            parsed = pd.to_datetime(df[column], errors="coerce")
            if parsed.notna().sum() > 0:
                dates.append(column)
    return dates


def _category_columns(df: pd.DataFrame, numeric_cols: list[str], date_cols: list[str]) -> list[str]:
    """Return non-numeric, non-date columns suitable as chart dimensions."""
    excluded = set(numeric_cols) | set(date_cols)
    categories = []
    for column in df.columns:
        if column in excluded:
            continue
        non_null = df[column].dropna()
        if non_null.empty:
            continue
        categories.append(column)
    return categories


def _format_metric_value(value):
    """Format metric values compactly for Streamlit KPI cards."""
    if pd.isna(value):
        return "N/A"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    try:
        numeric = float(value)
    except Exception:
        return str(value)
    if abs(numeric) >= 1_000_000:
        return f"{numeric / 1_000_000:.2f}M"
    if abs(numeric) >= 1_000:
        return f"{numeric:,.0f}"
    if numeric.is_integer():
        return f"{numeric:.0f}"
    return f"{numeric:.2f}"


def _business_label(name: str) -> str:
    """Convert technical column names into readable labels for business users."""
    text = str(name or "")
    if "__" in text:
        text = text.split("__", 1)[1]
    replacements = {
        "metric_value": "value",
        "row_count": "number of records",
        "distinct_count": "number of distinct values",
        "aggregated_value": "value",
        "soCustomerName1": "customer",
        "poSupplierName1": "supplier",
        "manufacturedBy": "manufacturer",
        "MasterCode_cleaned": "part reference",
        "poNetOrderPrice_EUR": "purchase price EUR",
        "soNetPrice_EUR": "sales price EUR",
        "EINEnetPrice_EUR": "PIR price EUR",
    }
    if text in replacements:
        return replacements[text]
    text = text.replace("_cleaned", "").replace("_EUR", " EUR")
    text = text.replace("_", " ")
    return text.strip() or str(name)


def _preferred_metric_column(df: pd.DataFrame, numeric_cols: list[str]) -> Optional[str]:
    """Choose the most meaningful metric column for automatic charts."""
    if "metric_value" in df.columns:
        return "metric_value"
    priority_tokens = [
        "count", "amount", "value", "price", "eur", "quantity", "qty", "total", "avg", "sum",
    ]
    for token in priority_tokens:
        for column in numeric_cols:
            if token in str(column).lower():
                return column
    return numeric_cols[-1] if numeric_cols else None


def _preferred_category_column(df: pd.DataFrame, category_cols: list[str]) -> Optional[str]:
    """Choose a useful categorical dimension while avoiding near-unique IDs."""
    preferred_tokens = [
        "group_", "supplier", "customer", "country", "manufacturer", "unspsc",
        "plant", "classification", "lifecycle", "part", "code",
    ]
    for token in preferred_tokens:
        for column in category_cols:
            if token in str(column).lower():
                return column
    if not category_cols:
        return None
    row_count = max(len(df), 1)
    ranked = sorted(
        category_cols,
        key=lambda col: (
            df[col].nunique(dropna=True) / row_count,
            -df[col].notna().sum(),
        ),
    )
    return ranked[0]


def _render_scalar_metrics(df: pd.DataFrame) -> bool:
    """Render one-row scalar SQL results as KPI metric cards with readable labels."""
    scalar_cols = [
        col for col in ["row_count", "distinct_count", "aggregated_value", "exists_flag"]
        if col in df.columns
    ]
    if not scalar_cols or len(df) != 1:
        return False

    cols = st.columns(min(len(scalar_cols), 3))
    for idx, col in enumerate(scalar_cols):
        value = df.iloc[0][col]
        label = _business_label(col)
        cols[idx % len(cols)].metric(label.title(), _format_metric_value(value))
    return True


def _render_dataset_profile(df: pd.DataFrame, numeric_cols: list[str], category_cols: list[str]) -> None:
    """Show compact profiling information for the returned SQL result."""
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Rows", f"{len(df):,}")
    c2.metric("Columns", f"{len(df.columns):,}")
    c3.metric("Numeric fields", f"{len(numeric_cols):,}")
    c4.metric("Dimension fields", f"{len(category_cols):,}")


def _render_top_categories(
    df: pd.DataFrame,
    category_col: str,
    metric_col: str,
    key_prefix: str,
) -> bool:
    """Render a labelled horizontal bar chart from a dimension and metric."""
    import altair as alt

    chart_df = df[[category_col, metric_col]].copy()
    chart_df[metric_col] = pd.to_numeric(chart_df[metric_col], errors="coerce")
    chart_df[category_col] = chart_df[category_col].fillna("Unknown").astype(str)
    chart_df = chart_df.dropna(subset=[metric_col])
    if chart_df.empty:
        return False

    grouped = (
        chart_df.groupby(category_col, dropna=False)[metric_col]
        .sum()
        .sort_values(ascending=False)
        .head(20)
        .reset_index()
    )
    if grouped.empty:
        return False

    label_cat = _business_label(category_col)
    label_metric = _business_label(metric_col)

    chart = (
        alt.Chart(grouped)
        .mark_bar()
        .encode(
            x=alt.X(
                f"{metric_col}:Q",
                title=label_metric,
                axis=alt.Axis(format="~s", labelAngle=0),
            ),
            y=alt.Y(
                f"{category_col}:N",
                title=label_cat,
                sort="-x",
                axis=alt.Axis(labelLimit=200),
            ),
            color=alt.Color(
                f"{metric_col}:Q",
                scale=alt.Scale(scheme="blues"),
                legend=alt.Legend(title=label_metric, orient="right"),
            ),
            tooltip=[
                alt.Tooltip(f"{category_col}:N", title=label_cat),
                alt.Tooltip(f"{metric_col}:Q", title=label_metric, format=",.2f"),
            ],
        )
        .properties(
            title=alt.TitleParams(
                text=f"Top {len(grouped)} — {label_cat} by {label_metric}",
                anchor="start",
                fontSize=14,
            ),
            height=max(220, len(grouped) * 28),
        )
    )
    st.altair_chart(chart, use_container_width=True)

    with st.expander("Top values table", expanded=False):
        display = grouped.copy()
        display.columns = [label_cat, label_metric]
        st.dataframe(display, use_container_width=True, hide_index=True)
    return True


def _render_time_series(df: pd.DataFrame, date_col: str, metric_col: str) -> bool:
    """Render a monthly trend line chart with axis labels and tooltips."""
    import altair as alt

    chart_df = df[[date_col, metric_col]].copy()
    chart_df[date_col] = pd.to_datetime(chart_df[date_col], errors="coerce")
    chart_df[metric_col] = pd.to_numeric(chart_df[metric_col], errors="coerce")
    chart_df = chart_df.dropna()
    if chart_df.empty:
        return False

    monthly = (
        chart_df.set_index(date_col)
        .sort_index()[metric_col]
        .resample("MS")
        .sum()
        .dropna()
    )
    if monthly.empty:
        return False

    label_metric = _business_label(metric_col)
    plot_df = monthly.reset_index()
    plot_df.columns = ["date", "value"]

    line = (
        alt.Chart(plot_df)
        .mark_line(point=alt.OverlayMarkDef(color="#1f77b4", size=60), color="#1f77b4")
        .encode(
            x=alt.X(
                "date:T",
                title="Month",
                axis=alt.Axis(format="%b %Y", labelAngle=-45),
            ),
            y=alt.Y(
                "value:Q",
                title=label_metric,
                axis=alt.Axis(format="~s"),
            ),
            tooltip=[
                alt.Tooltip("date:T", title="Month", format="%B %Y"),
                alt.Tooltip("value:Q", title=label_metric, format=",.2f"),
            ],
        )
        .properties(
            title=alt.TitleParams(
                text=f"Monthly trend — {label_metric}",
                anchor="start",
                fontSize=14,
            ),
            height=260,
        )
    )
    st.altair_chart(line, use_container_width=True)
    return True


def _render_sql_visualizations(dataframes: dict):
    """Render professional automatic charts from SQL results."""
    if not dataframes:
        return

    st.markdown("Charts and key figures")

    for key, df in dataframes.items():
        if df is None or df.empty:
            continue

        analysis_df = df.copy().head(5000)
        numeric_cols = _numeric_columns(analysis_df)
        date_cols = _date_columns(analysis_df)
        category_cols = _category_columns(analysis_df, numeric_cols, date_cols)

        with st.expander(f"Charts - {key}", expanded=True):
            if _render_scalar_metrics(analysis_df):
                continue

            _render_dataset_profile(analysis_df, numeric_cols, category_cols)

            metric_col = _preferred_metric_column(analysis_df, numeric_cols)
            category_col = _preferred_category_column(analysis_df, category_cols)
            rendered = False

            if category_col and metric_col:
                rendered = _render_top_categories(
                    analysis_df,
                    category_col=category_col,
                    metric_col=metric_col,
                    key_prefix=str(key),
                ) or rendered

            if date_cols and metric_col:
                rendered = _render_time_series(
                    analysis_df,
                    date_col=date_cols[0],
                    metric_col=metric_col,
                ) or rendered

            if numeric_cols:
                with st.expander("Number summary", expanded=False):
                    summary = analysis_df[numeric_cols].apply(pd.to_numeric, errors="coerce").describe().T
                    st.dataframe(summary, use_container_width=True)

            if not rendered:
                st.caption("No reliable automatic chart for this result. Use the table preview for inspection.")


def _execute_query(orchestrator: RAGOrchestrator, query: str, top_k: int, llm_id: Optional[str] = None):
    """Execute a user question or an auto-launched prompt."""
    if not query or not query.strip():
        return

    _append_message("user", query)

    with st.spinner("Looking for the best answer..."):
        try:
            result = orchestrator.run(
                query,
                top_k=top_k,
                active_prompt=(
                    st.session_state.active_prompt.get("prompt")
                    if st.session_state.active_prompt
                    else None
                ),
                focus_upload_session_id=(
                    st.session_state.upload_session_id
                    if st.session_state.get("focus_recent_uploads")
                    else None
                ),
                llm_id=llm_id or st.session_state.get("selected_llm_id"),
            )
        except Exception as exc:
            result = {
                "route_info": {
                    "route": "error",
                    "reason": str(exc),
                    "tables": [],
                    "original_question": query,
                    "resolved_question": query,
                },
                "answer": (
                    "The assistant could not complete the request. "
                    f"Runtime error: {exc}"
                ),
                "sql_result": {"dataframes": {}, "documents": [], "sql_map": {}, "plan": {}},
                "kb_docs": [],
                "excel_bytes": None,
            }

    answer = _build_answer(query, result)
    _append_message("assistant", answer)

    st.session_state.last_result = result
    _sync_current_conversation()


# -----------------------------------------------------------------------------
# Feedback
# -----------------------------------------------------------------------------
def _render_feedback_form():
    """Render feedback form and save to Dataiku dataset feedbacks."""
    st.markdown("---")
    st.subheader("📝 Feedback")

    last_question = _get_last_user_question()
    last_answer = _get_last_assistant_answer()

    with st.form("feedback_form", clear_on_submit=True):
        question_value = st.text_area(
            "Question",
            value=last_question,
            height=100,
        )

        appreciation_value = st.text_area(
            "Appreciation",
            placeholder="Ex: Very helpful / Not accurate / Need more details / Correct answer...",
            height=120,
        )

        submitted = st.form_submit_button("Save feedback")

        if submitted:
            if not question_value.strip():
                st.warning("Please provide a question.")
            elif not appreciation_value.strip():
                st.warning("Please provide an appreciation.")
            else:
                success = save_feedbacks(
                    [
                        {
                            "question": question_value.strip(),
                            "appreciation": appreciation_value.strip(),
                            "created_at": datetime.now().isoformat(),
                            "answer_preview": (last_answer or "")[:1000],
                        }
                    ]
                )

                if success:
                    st.success("Feedback saved successfully.")
                else:
                    st.error("Unable to save feedback.")


# -----------------------------------------------------------------------------
# Main app
# -----------------------------------------------------------------------------
def run_app():
    """Render the Streamlit application and handle all user interactions."""
    st.set_page_config(
        page_title=APP_TITLE,
        layout="wide",
        initial_sidebar_state="expanded",
    )

    _init_state()
    inject_css()

    from .schema_registry import _SCHEMA_LOAD_ERROR
    if _SCHEMA_LOAD_ERROR:
        st.error(f"Schema registry not loaded: {_SCHEMA_LOAD_ERROR}")
        st.stop()

    if st.session_state.show_library:
        render_library_page()
        return

    if st.session_state.show_about:
        render_about_page()
        return

    if st.session_state.show_admin:
        render_admin_page()
        return

    orchestrator = RAGOrchestrator()
    top_k = int(st.session_state.selected_top_k)

    # -------------------------------------------------------------------------
    # Sidebar
    # -------------------------------------------------------------------------
    with st.sidebar:
        logo_path = Path(__file__).resolve().parent / "assets" / "image.png"
        if logo_path.exists():
            st.image(str(logo_path), width=190)
        else:
            st.markdown("# ALSTOM")
        

        if st.button("About this assistant", use_container_width=True):
            st.session_state.show_about = True
            st.session_state.show_library = False
            st.session_state.show_admin = False
            _safe_rerun()

        hr()

        # Conversations history
        st.subheader("💬Conversations")
        st.caption(f"{len(st.session_state.conversations)} saved conversation(s)")
        _render_ui_notice()

        if st.button("➕New chat", use_container_width=True):
            _new_conversation()

        conversations = sorted(
            st.session_state.conversations.values(),
            key=lambda x: x.get("updated_at", ""),
            reverse=True,
        )

        for conv in conversations:
            is_active = conv["id"] == st.session_state.active_conversation_id
            title = conv.get("title") or "New chat"
            label = f"✅ {title}" if is_active else title

            c1, c2 = st.columns([0.82, 0.18])
            if c1.button(label, key=f"conv_{conv['id']}", use_container_width=True):
                if not is_active:
                    _load_conversation(conv["id"])

            can_delete = len(conversations) > 1
            delete_help = (
                "Delete this conversation."
                if can_delete
                else "Create a new chat before deleting this one. At least one conversation must remain."
            )
            if c2.button("🗑️", key=f"del_conv_{conv['id']}", disabled=not can_delete, help=delete_help):
                _delete_conversation(conv["id"])

        if len(conversations) == 1:
            st.caption("One conversation must remain. Use Clear current chat to empty it, or create a new chat before deleting it.")

        hr()

        # Profile
        st.subheader("👤Profile & Context")
        profile_options = ["Choose...", "Key account manager", "Pricing Manager", "Data Scientist"]

        current_index = 0
        if st.session_state.user_profile in profile_options:
            current_index = profile_options.index(st.session_state.user_profile)

        selected_prof = st.selectbox("Your profile:", profile_options, index=current_index)
        if selected_prof != "Choose...":
            st.session_state.user_profile = selected_prof

        hr()

        # Prompt selection
        if st.session_state.user_profile:
            st.subheader("Instructions")
            relevant_prompts = [
                p
                for p in st.session_state.prompt_list
                if p.get("profil") == st.session_state.user_profile
            ]

            prompt_values = ["Choose..."] + [
                p.get("prompt", "")
                for p in relevant_prompts
                if p.get("prompt")
            ]

            selected_p_prompt = st.selectbox("Select your prompt:", prompt_values)

            if selected_p_prompt == "Choose...":
                st.session_state.active_prompt = None
            else:
                st.session_state.active_prompt = next(
                    (p for p in relevant_prompts if p.get("prompt") == selected_p_prompt),
                    None,
                )

            previous_value = st.session_state.last_selected_prompt_value
            if selected_p_prompt != previous_value:
                st.session_state.last_selected_prompt_value = selected_p_prompt

                if selected_p_prompt != "Choose...":
                    st.session_state.pending_query = selected_p_prompt
                    _safe_rerun()

            if st.button("Manage prompt library", use_container_width=True):
                st.session_state.show_library = True
                st.session_state.show_admin = False
                st.session_state.show_about = False
                _safe_rerun()

        hr()

        # Upload docs
        st.subheader("Documents upload")
        st.checkbox(
            "Focus answers on recently uploaded documents",
            key="focus_recent_uploads",
            help="Prioritize documents indexed in this upload session for Knowledge Bank answers.",
        )
        st.caption(f"Upload session: {st.session_state.upload_session_id}")
        files = st.file_uploader(
            "📂Add documents to the Knowledge Bank",
            accept_multiple_files=True,
            type=[ext.replace(".", "") for ext in sorted(UPLOAD_ALLOWED_EXTENSIONS)],
        )

        if files:
            if st.button("Index uploaded documents", use_container_width=True):
                with st.spinner("Indexing uploaded documents..."):
                    report = index_uploaded_files_with_report(
                        files,
                        upload_session_id=st.session_state.upload_session_id,
                        conversation_id=st.session_state.active_conversation_id,
                        user_profile=st.session_state.get("user_profile"),
                        save_raw=True,
                    )
                st.session_state.upload_reports.append(report)
                _sync_current_conversation()
                st.success(
                    "Indexed "
                    f"{report.get('indexed_file_count', 0)} files, "
                    f"{report.get('docs_count', 0)} extracted documents, "
                    f"{report.get('chunks_count', 0)} chunks."
                )
                if report.get("rejected_count", 0):
                    st.warning(f"{report['rejected_count']} file(s) rejected or failed.")

        if st.session_state.upload_reports:
            latest_report = st.session_state.upload_reports[-1]
            with st.expander("Latest upload report", expanded=False):
                st.caption(
                    f"Session {latest_report.get('upload_session_id')} | "
                    f"Conversation {latest_report.get('conversation_id')}"
                )
                for item in latest_report.get("files", []):
                    st.markdown(
                        f"- {item.get('filename')} | {item.get('status')} | "
                        f"{round(item.get('size_bytes', 0) / 1024 / 1024, 2)} MB | "
                        f"{item.get('chunks_count', 0)} chunks"
                    )
                    if item.get("errors"):
                        st.caption("; ".join(item["errors"]))

        hr()

        # Actions
        st.subheader("Actions")

        if st.button("🧹Clear current chat", use_container_width=True):
            st.session_state.messages = []
            st.session_state.last_result = None
            st.session_state.upload_reports = []
            st.session_state.upload_session_id = f"upload_{_now_id()}"
            st.session_state.pending_query = None
            st.session_state.pending_queries = []
            clear_memory()
            _sync_current_conversation()
            _safe_rerun()

        if st.session_state.messages:
            export_chat_to_excel(
                st.session_state.messages,
                _result_sources_payload(),
                filename="parts_overhaul_chat.xlsx",
            )

        st.subheader("Conversation memory")
        mem = get_memory()
        if mem:
            st.caption(f"{len(mem)} turns stored for this conversation.")
            for idx, item in enumerate(memory_preview(), start=1):
                st.caption(f"{idx}. {item['question'][:80]}")
        else:
            st.caption("No memory yet for this conversation.")

        hr()

        with st.expander("Advanced Options", expanded=False):
            st.markdown("🛠️Settings")
            st.slider(
                "Top K document sources",
                min_value=1,
                max_value=15,
                key="selected_top_k",
                help="Number of Knowledge Bank documents used to answer document or hybrid questions.",
            )

            selected_llm_index = (
                LLM_OPTIONS.index(st.session_state.selected_llm_id)
                if st.session_state.selected_llm_id in LLM_OPTIONS
                else 0
            )
            st.selectbox(
                "LLM",
                options=LLM_OPTIONS,
                index=selected_llm_index,
                key="selected_llm_id",
                help="Model used for routing, SQL intent refinement and final answer generation.",
            )

            st.caption(
                f"Current: Top K {st.session_state.selected_top_k} | "
                f"{st.session_state.selected_llm_id}"
            )

            st.markdown("🔐Admin")
            if st.button("Open admin panel", use_container_width=True):
                st.session_state.show_admin = True
                st.session_state.show_about = False
                st.session_state.show_library = False
                _safe_rerun()

    # -------------------------------------------------------------------------
    # Main layout
    # -------------------------------------------------------------------------
    st.title(APP_TITLE)
    st.info(APP_SUBTITLE)

    col_chat, col_sources = st.columns([1.5, 1.0])

    # -------------------------------------------------------------------------
    # Chat column
    # -------------------------------------------------------------------------
    with col_chat:
        st.markdown('<div class="rag-chat-panel-marker"></div>', unsafe_allow_html=True)
        profile = st.session_state.user_profile or "No profile selected"
        current_title = _current_conversation().get("title", "New chat")
        st.markdown(f"### Chat Assistant - {profile}")
        st.caption(f"Conversation: {current_title}")

        chat_container = _safe_container(height=400)

        with chat_container:
            for m in st.session_state.messages:
                with st.chat_message(m["role"]):
                    st.write(m["content"])
                    if m.get("ts"):
                        st.caption(m["ts"])

        # Execute all prompts from library
        if st.session_state.pending_queries:
            pending_queries = list(st.session_state.pending_queries)
            st.session_state.pending_queries = []

            for pending_query in pending_queries:
                _execute_query(
                    orchestrator,
                    pending_query,
                    top_k,
                    llm_id=st.session_state.selected_llm_id,
                )

            _safe_rerun()

        # Execute one selected prompt from sidebar
        if st.session_state.pending_query:
            pending_query = st.session_state.pending_query
            st.session_state.pending_query = None
            _execute_query(
                orchestrator,
                pending_query,
                top_k,
                llm_id=st.session_state.selected_llm_id,
            )
            _safe_rerun()

        # Manual user question
        if query := st.chat_input("Ask your question here..."):
            _execute_query(
                orchestrator,
                query,
                top_k,
                llm_id=st.session_state.selected_llm_id,
            )
            _safe_rerun()

    # -------------------------------------------------------------------------
    # Sources column
    # -------------------------------------------------------------------------
    with col_sources:
        st.markdown('<div class="rag-sources-panel-marker"></div>', unsafe_allow_html=True)
        st.subheader("📎What was used")
        result = st.session_state.get("last_result")

        if not result:
            st.info(
                "After your first question, this panel will show the data or documents used, "
                "the result preview, charts, export button, and the SQL kept for verification."
            )
        else:
            route_info = result["route_info"]
            route_display = {
                "sql": "PostgreSQL business data",
                "document": "Knowledge Bank documents",
                "hybrid": "PostgreSQL business data and Knowledge Bank documents",
                "forbidden": "Blocked read-only request",
            }.get(route_info["route"], ROUTE_LABELS.get(route_info["route"], route_info["route"]))
            st.markdown(f"Information used: {route_display}")

            resolved_question = route_info.get("resolved_question")
            original_question = route_info.get("original_question")
            if resolved_question and original_question and resolved_question != original_question:
                with st.expander("Question understood with conversation context", expanded=False):
                    st.write(resolved_question)

            tables = route_info.get("tables", [])
            if tables:
                st.caption(f"Business data area: {', '.join(tables)}")

            # KB confidence
            kb_docs = result.get("kb_docs", [])
            if route_info["route"] in {"document", "hybrid"}:
                last_question = _get_last_user_question()
                confidence_level, confidence_score, confidence_docs = confidence_from_docs(
                    last_question,
                    kb_docs,
                )
                st.markdown("Document match")
                st.caption(
                    f"Quality: {confidence_level} | "
                    f"Documents used: {confidence_docs}"
                )

            # SQL executed
            sql_result = result.get("sql_result", {})
            sql_map = sql_result.get("sql_map", {})
            if sql_map:
                st.markdown("SQL kept for verification")
                for key, sql in sql_map.items():
                    with st.expander(f"Verification SQL - {key}", expanded=False):
                        st.code(sql, language="sql")

            # SQL previews
            dataframes = sql_result.get("dataframes", {})
            if dataframes:
                st.markdown("Result preview")
                for key, df in dataframes.items():
                    with st.expander(f"Table preview - {key}", expanded=False):
                        if df is not None and not df.empty:
                            st.dataframe(df.head(200))
                        else:
                            st.caption("No rows found.")
                _render_sql_visualizations(dataframes)

            # KB docs
            if kb_docs:
                st.markdown("Documents used")
                for idx, doc in enumerate(kb_docs[:10], start=1):
                    label = (
                        doc.metadata.get("source")
                        or doc.metadata.get("file")
                        or f"Document {idx}"
                    )
                    with st.expander(f"Document {idx} - {label}", expanded=False):
                        st.write(doc.page_content)

            # Excel export
            excel_payload = result.get("excel_bytes")

            if excel_payload is None:
                sql_result = result.get("sql_result", {})
                if sql_result.get("sql_map") or sql_result.get("dataframes"):
                    from .excel_exporter import build_sql_results_excel

                    excel_payload = build_sql_results_excel(
                        sql_result,
                        question=_get_last_user_question(),
                    )

            if excel_payload and len(excel_payload) > 0:
                _frames = (sql_result.get("dataframes") or {})
                total_rows = sum(
                    len(df) for df in _frames.values()
                    if df is not None and not df.empty
                )
                _intent = (sql_result.get("plan") or {}).get("intent") or {}
                is_export_expanded = bool(_intent.get("export_expanded"))

                row_label = f"{total_rows:,} rows" if total_rows > 0 else ""
                btn_label = (
                    f"Download result as Excel ({row_label})"
                    if row_label
                    else "Download result as Excel"
                )
                st.download_button(
                    btn_label,
                    data=excel_payload,
                    file_name="sql_results_export.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"download_sql_excel_{st.session_state.active_conversation_id}",
                )
                if is_export_expanded:
                    st.caption(f"Full export: all available rows included (up to {total_rows:,}).")
                elif total_rows >= 195:
                    st.caption(
                        "This export contains the first rows of the result. "
                        "To get all rows, ask: \"Export all results to Excel\"."
                    )
            else:
                st.caption("No SQL result is available to export for this answer.")

            _render_feedback_form()


# -----------------------------------------------------------------------------
# Prompt library
# -----------------------------------------------------------------------------
def render_library_page():
    """Prompt management page."""
    st.header("Prompts Library")
    st.info(f"Managing instructions for profile: {st.session_state.user_profile}")

    if st.button("⬅️Back to Chat"):
        st.session_state.show_library = False
        _safe_rerun()

    relevant = [
        p
        for p in st.session_state.prompt_list
        if p.get("profil") == st.session_state.user_profile
    ]

    if relevant:
        if st.button("▶️Run all prompts", use_container_width=True):
            st.session_state.pending_queries = [
                p.get("prompt")
                for p in relevant
                if p.get("prompt")
            ]
            st.session_state.active_prompt = None
            st.session_state.show_library = False
            _safe_rerun()
    else:
        st.info("No prompts available for this profile.")

    with st.expander("➕Create a new business prompt", expanded=False):
        with st.form("new_prompt"):
            n_nom = st.text_input("Prompt name (e.g. Quote Analysis)")
            n_content = st.text_area("System instructions (precise instructions)")

            if st.form_submit_button("Save"):
                if not st.session_state.user_profile:
                    st.warning("Please select a profile first.")
                elif not n_nom.strip():
                    st.warning("Please provide a prompt name.")
                elif not n_content.strip():
                    st.warning("Please provide prompt instructions.")
                else:
                    new_p = {
                        "id": int(datetime.now().timestamp()),
                        "nom": n_nom.strip(),
                        "profil": st.session_state.user_profile,
                        "prompt": n_content.strip(),
                    }
                    st.session_state.prompt_list.append(new_p)
                    save_prompts_to_dss(st.session_state.prompt_list)
                    st.success("Prompt added!")
                    _safe_rerun()

    for p in relevant:
        with _safe_container(border=True):
            c1, c2 = st.columns([4, 1])

            c1.markdown(f"{p.get('nom', 'Unnamed prompt')}")
            prompt_text = p.get("prompt", "")
            c1.caption((prompt_text[:150] + "...") if len(prompt_text) > 150 else prompt_text)

            if c2.button("🗑️Delete", key=f"del_{p.get('id')}"):
                st.session_state.prompt_list = [
                    pr
                    for pr in st.session_state.prompt_list
                    if pr.get("id") != p.get("id")
                ]
                save_prompts_to_dss(st.session_state.prompt_list)
                _safe_rerun()


def render_admin_page():
    """Admin page placeholder until the admin scope is specified."""
    st.title("🔐Admin")

    if st.button("⬅️Back to Chat"):
        st.session_state.show_admin = False
        _safe_rerun()

    st.info("The administration options (which this section should control) will be added after the APP is declared in AZURE by IS&T.")

    st.markdown("### Current runtime settings")
    st.write(
        {
            "selected_llm_id": st.session_state.get("selected_llm_id"),
            "selected_top_k": st.session_state.get("selected_top_k"),
            "conversations": len(st.session_state.get("conversations", {})),
        }
    )


def render_about_page():
    """Business-facing explanation page for the assistant."""
    st.title("About Parts & Overhaul Assistant")

    if st.button("⬅️Back to Chat"):
        st.session_state.show_about = False
        _safe_rerun()

    st.markdown(
        """
## What this solution does

This assistant helps the ALSTOM Parts & Overhaul team answer day-to-day
business questions using two types of information:

- PostgreSQL business data: master data, sales orders, purchase orders and PIR data.
- Knowledge Bank documents: procedures, manuals, SharePoint documents and files uploaded in the app.

It can answer factual questions, retrieve procedures, combine data and
documentation, generate simple charts and export results to Excel. The SQL is
still visible for verification, but users do not need to understand SQL to use
the assistant.
"""
    )

    st.markdown("## When to ask a PostgreSQL business data question")
    st.markdown(
        """
Use PostgreSQL business data questions when you need numbers, lists, rankings, dates, prices,
customers, suppliers, parts or orders.

Good examples:

- How many purchase orders were created in 2024?
- Top 10 suppliers by total purchase amount.
- Quels sont les 5 meilleurs fournisseurs par montant achat ?
- What is the minimum purchase price by country?
- How many suppliers purchased part "ABC123"?
- Which suppliers have the highest purchase amount for parts in UNSPSC 25174400?
- Compare average purchase price and average sales price for part "ABC123".
- Show PO records for supplier "ABC Supplier" and country "France".
- Count PO records for country France or Germany.
- Show sales orders for customer "ACME" and part "ABC123" in the last 6 months.
- Export all PO records for supplier "ABC Supplier" to Excel.
"""
    )

    st.markdown("## When to ask a Knowledge Bank document question")
    st.markdown(
        """
Use Knowledge Bank document questions when you need a procedure, policy, explanation, template,
manual or information from uploaded files.

Good examples:

- What advantages does the acquisition of Ametsis bring?
- What M&A opportunities have been identified for the future?
- Summarize the document I just uploaded.
- Which suppliers appear in the uploaded CSV?
- Answer only using recently uploaded documents.
"""
    )

    st.markdown("## SQL metric behavior")
    st.markdown(
        """
The SQL layer applies business rules before compiling SQL:

- average, minimum and maximum price questions use unit-price columns;
- total amount and value questions use line-value columns when available;
- supplier/customer count questions for a part count distinct suppliers or customers;
- UNSPSC purchase questions join MD to PO, and UNSPSC sales/customer questions join MD to SO;
- purchase-vs-sales average comparisons run independent PO and SO aggregate queries to avoid duplicated rows from joins;
- French analytical wording such as fournisseurs par montant achat and moyenne du prix achat par pays is supported.
"""
    )

    st.markdown("## How to get better answers")
    st.markdown(
        """
Be precise. The best questions usually contain:

- the business object: part, supplier, customer, order, UNSPSC, manufacturer;
- the source context: business data, document, uploaded file, MD, SO, PO or PIR;
- the metric: count, average price, total amount, latest record, top 10;
- filters: country, supplier, customer, part number, year, date range;
- the expected output: list, ranking, comparison, chart, Excel export.

Recommended wording:

- Put exact values in quotes: supplier "ABC Supplier".
- Specify the table if you know it: PO records, SO records, PIR prices.
- Specify the period: in 2024, between 2022 and 2024, last 6 months.
- Use explicit filters: country France or Germany, price > 100.
- Use clear metric words: average price, minimum price, total amount, purchase amount, sales amount.
"""
    )

    st.markdown("## Uploading files")
    st.markdown(
        """
Supported upload formats:

- PDF, TXT, MD, DOC, DOCX, PPT, PPTX, HTML, HTM
- CSV, XLS, XLSX

After upload:

1. Click Index uploaded documents.
2. Check the upload report.
3. Enable Focus answers on recently uploaded documents when you want answers based mainly on those files.

Excel and CSV files are indexed as row groups with sheet name, row range and
column metadata. They are searchable as documents, not added as SQL tables.
"""
    )

    st.markdown("## Exports and visualizations")
    st.markdown(
        """
For SQL results, the app can display:

- KPI cards for counts and aggregate values;
- Top 20 bar charts;
- monthly trends when dates are available;
- numeric summaries;
- table previews.

SQL Excel exports contain two sheets:

- question: the original question and executed SQL metadata;
- result: the result table.

For explicit list exports, the assistant increases the row limit up to the
configured export cap. Top N exports keep the requested Top N limit.
"""
    )

    st.markdown("## Important limits")
    st.markdown(
        """
The assistant is read-only. It blocks destructive database requests such as
delete, update, insert, drop, truncate and alter.

The assistant does not invent values. If the SQL result or document retrieval is
empty, it should say so and show which source was checked.

If an answer looks surprising, open the right panel and inspect:

- the information source used;
- the SQL query kept for verification;
- the result preview;
- the documents used.
"""
    )
