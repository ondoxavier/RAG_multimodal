"""
Conversation memory stored in Streamlit session_state.

The memory keeps the full active conversation, while the prompt renderer applies
only a character budget so the LLM call remains usable on long chats.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import streamlit as st

from .config import MEMORY_PREVIEW_TURNS, MEMORY_PROMPT_MAX_CHARS


MEMORY_KEY = "conversation_memory"


def init_memory() -> None:
    """Ensure the Streamlit session has an initialized memory list."""
    try:
        if MEMORY_KEY not in st.session_state:
            st.session_state[MEMORY_KEY] = []
    except Exception:
        pass


def get_memory() -> List[Dict[str, Any]]:
    """Return the active conversation memory from Streamlit session state."""
    try:
        init_memory()
        return st.session_state[MEMORY_KEY]
    except Exception:
        return []


def set_memory(items: Optional[List[Dict[str, Any]]]) -> None:
    """Replace the active conversation memory with a saved memory snapshot."""
    try:
        st.session_state[MEMORY_KEY] = list(items or [])
    except Exception:
        pass


def clear_memory() -> None:
    """Remove all memory turns from the active conversation."""
    try:
        st.session_state[MEMORY_KEY] = []
    except Exception:
        pass


def add_turn(
    user_question: str,
    assistant_answer: str,
    route: str,
    tables=None,
    sql_map=None,
    resolved_question: Optional[str] = None,
) -> None:
    """Append one completed user/assistant turn to structured memory."""
    try:
        init_memory()
        st.session_state[MEMORY_KEY].append(
            {
                "question": user_question,
                "resolved_question": resolved_question or user_question,
                "answer": assistant_answer,
                "route": route,
                "tables": [str(t) for t in (tables or [])],
                "sql_map": dict(sql_map or {}),
            }
        )
    except Exception:
        pass


def rebuild_memory_from_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Rebuild memory from UI messages when older conversations do not yet have
    structured memory saved.
    """
    rebuilt: List[Dict[str, Any]] = []
    pending_question = None

    for message in messages or []:
        role = message.get("role")
        content = message.get("content", "")

        if role == "user":
            pending_question = content
        elif role == "assistant" and pending_question is not None:
            rebuilt.append(
                {
                    "question": pending_question,
                    "resolved_question": pending_question,
                    "answer": content,
                    "route": "unknown",
                    "tables": [],
                    "sql_map": {},
                }
            )
            pending_question = None

    return rebuilt


def _truncate_from_start(text: str, max_chars: int = MEMORY_PROMPT_MAX_CHARS) -> str:
    """Keep the most recent text when a prompt block exceeds the budget."""
    if len(text) <= max_chars:
        return text
    return (
        "[Earlier conversation omitted because the memory prompt exceeded "
        "the character budget. Full structured memory remains stored in session.]\n"
        + text[-max_chars:]
    )


def memory_as_prompt_block(max_chars: int = MEMORY_PROMPT_MAX_CHARS) -> str:
    """
    Render the full active conversation for prompts within a character budget.
    """
    items = get_memory()
    if not items:
        return "No conversation memory."

    lines = [f"Conversation memory: {len(items)} previous turns."]
    for idx, item in enumerate(items, start=1):
        lines.append(f"Turn {idx}")
        lines.append(f"- user_question: {item.get('question', '')}")
        if item.get("resolved_question") and item.get("resolved_question") != item.get("question"):
            lines.append(f"- resolved_question: {item.get('resolved_question', '')}")
        lines.append(f"- assistant_answer: {item.get('answer', '')}")
        lines.append(f"- route: {item.get('route', '')}")
        tables = item.get("tables")
        if tables and isinstance(tables, list):
            lines.append(f"- tables: {', '.join(str(t) for t in tables)}")
        if item.get("sql_map"):
            lines.append(f"- sql_targets: {', '.join(item['sql_map'].keys())}")

    return _truncate_from_start("\n".join(lines), max_chars=max_chars)


def memory_preview(limit: int = MEMORY_PREVIEW_TURNS) -> List[Dict[str, Any]]:
    """Return the last memory turns for compact sidebar display."""
    init_memory()
    if limit <= 0:
        return list(st.session_state[MEMORY_KEY])
    return st.session_state[MEMORY_KEY][-limit:]
