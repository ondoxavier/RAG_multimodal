"""
Backward-compatible upload indexing helpers.

The canonical implementation lives in kb_retriever.py. This module remains so
older imports keep working.
"""

from __future__ import annotations

from .kb_retriever import index_uploaded_files, search_documents


def search_answer(query: str, top_k: int = 5):
    """Compatibility alias for older code."""
    return search_documents(query, top_k=top_k)
