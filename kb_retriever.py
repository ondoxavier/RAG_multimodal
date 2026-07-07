"""
Knowledge Bank retrieval layer for Dataiku DSS14 / Code Studio.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st
try:
    from langchain.docstore.document import Document
except Exception:
    from langchain_core.documents import Document
try:
    from langchain.text_splitter import RecursiveCharacterTextSplitter
except Exception:
    class RecursiveCharacterTextSplitter:
        """Small local fallback used only when LangChain text splitters are absent."""

        def __init__(self, chunk_size: int = 900, chunk_overlap: int = 120):
            self.chunk_size = max(1, int(chunk_size))
            self.chunk_overlap = max(0, min(int(chunk_overlap), self.chunk_size - 1))

        def split_documents(self, documents):
            chunks = []
            step = max(1, self.chunk_size - self.chunk_overlap)
            for doc in documents:
                text = getattr(doc, "page_content", "") or ""
                metadata = dict(getattr(doc, "metadata", {}) or {})
                if not text:
                    continue
                for start in range(0, len(text), step):
                    content = text[start:start + self.chunk_size]
                    if content:
                        chunks.append(Document(page_content=content, metadata=metadata))
            return chunks

try:
    import dataiku
    from dataiku.langchain.dku_llm import DKUChatLLM
except Exception:
    dataiku = None
    DKUChatLLM = Any

from .config import (
    DEFAULT_LLM_ID,
    DEFAULT_TOP_K,
    KB_ID,
    LLM_OPTIONS,
    UPLOAD_ALLOWED_EXTENSIONS,
    UPLOAD_CHUNK_OVERLAP,
    UPLOAD_CHUNK_SIZE,
    UPLOAD_FOCUS_RETRIEVAL_MULTIPLIER,
    UPLOAD_MAX_FILE_SIZE_MB,
    UPLOAD_RAW_FOLDER_ID,
)
from .loaders import clean_filename, load_any, save_file_to_dss
from .text_utils import keyword_score


def _resolve_llm_id(llm_id: Optional[str] = None) -> str:
    """Return a configured LLM id, preferring an explicit or session selection."""
    selected = str(llm_id or "").strip()
    if not selected:
        try:
            selected = str(st.session_state.get("selected_llm_id", "")).strip()
        except Exception:
            selected = ""
    if selected in LLM_OPTIONS:
        return selected
    return DEFAULT_LLM_ID


def _build_handles(llm_id: Optional[str] = None):
    """
    Build Dataiku project, Knowledge Bank, vector store, and LLM handles.

    This function is intentionally the only eager Dataiku entrypoint in this
    module so local UI previews can import the package without DSS installed.
    """
    if dataiku is None:
        raise RuntimeError(
            "Dataiku runtime is not available. Use Dataiku DSS Code Studio for live SQL/Knowledge Bank calls."
        )

    selected_llm_id = _resolve_llm_id(llm_id)
    client = dataiku.api_client()
    project = client.get_default_project()
    kb = dataiku.KnowledgeBank(KB_ID, project.project_key)
    vector_store = kb.as_langchain_vectorstore()
    llm = DKUChatLLM(llm_id=selected_llm_id, temperature=0)
    return project, kb, vector_store, llm


def get_project_kb_vectorstore_llm(llm_id: Optional[str] = None):
    """
    Cache DSS handles in Streamlit session_state to avoid expensive recreation.
    """
    selected_llm_id = _resolve_llm_id(llm_id)
    cache_key = f"rag_kb_handles::{selected_llm_id}"
    if cache_key not in st.session_state:
        st.session_state[cache_key] = _build_handles(selected_llm_id)
    return st.session_state[cache_key]


def get_llm(llm_id: Optional[str] = None) -> DKUChatLLM:
    """Return the cached DSS chat model for the selected LLM id."""
    _, _, _, llm = get_project_kb_vectorstore_llm(llm_id=llm_id)
    return llm


def search_documents(
    query: str,
    top_k: int = DEFAULT_TOP_K,
    focus_upload_session_id: Optional[str] = None,
) -> List[Document]:
    """
    Search the Knowledge Bank and return documents ranked by vector relevance
    with a small lexical boost.
    """
    _, _, vector_store, _ = get_project_kb_vectorstore_llm()
    retrieval_k = int(top_k)
    if focus_upload_session_id:
        retrieval_k = max(retrieval_k, int(top_k) * UPLOAD_FOCUS_RETRIEVAL_MULTIPLIER)

    docs = vector_store.similarity_search(query, k=retrieval_k)

    if focus_upload_session_id:
        focused_docs = [
            doc for doc in docs
            if (getattr(doc, "metadata", {}) or {}).get("upload_session_id") == focus_upload_session_id
        ]
        if focused_docs:
            docs = focused_docs[:int(top_k)]
        else:
            docs = docs[:int(top_k)]
    else:
        docs = docs[:int(top_k)]

    scored = []
    total = max(len(docs), 1)
    for rank, doc in enumerate(docs):
        vector_rank_score = (total - rank) / total
        lexical_score = keyword_score(query, doc.page_content)
        hybrid_score = (0.75 * vector_rank_score) + (0.25 * lexical_score)
        doc.metadata = dict(getattr(doc, "metadata", {}) or {})
        doc.metadata["keyword_score"] = round(lexical_score, 4)
        doc.metadata["hybrid_score"] = round(hybrid_score, 4)
        scored.append((hybrid_score, doc))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [doc for _, doc in scored]


def _file_size(uploaded_file) -> int:
    """Return the upload size while preserving the file pointer position."""
    size = getattr(uploaded_file, "size", None)
    if size is not None:
        return int(size)
    try:
        current = uploaded_file.tell()
        uploaded_file.seek(0, 2)
        size = uploaded_file.tell()
        uploaded_file.seek(current)
        return int(size)
    except Exception:
        return 0


def validate_uploaded_file(uploaded_file) -> Dict[str, Any]:
    """Validate extension, size, and emptiness before parsing/indexing."""
    filename = clean_filename(getattr(uploaded_file, "name", "uploaded_file"))
    suffix = Path(filename).suffix.lower()
    size_bytes = _file_size(uploaded_file)
    max_bytes = int(UPLOAD_MAX_FILE_SIZE_MB * 1024 * 1024)

    errors = []
    if not suffix:
        errors.append("Missing file extension.")
    elif suffix not in UPLOAD_ALLOWED_EXTENSIONS:
        errors.append(
            f"Unsupported file type '{suffix}'. Allowed: {', '.join(sorted(UPLOAD_ALLOWED_EXTENSIONS))}"
        )
    if size_bytes <= 0:
        errors.append("Empty file.")
    if size_bytes > max_bytes:
        errors.append(f"File too large ({round(size_bytes / 1024 / 1024, 2)} MB > {UPLOAD_MAX_FILE_SIZE_MB} MB).")

    return {
        "filename": filename,
        "extension": suffix,
        "size_bytes": size_bytes,
        "valid": not errors,
        "errors": errors,
    }


def _upload_target_path(upload_session_id: str, conversation_id: str, filename: str) -> str:
    """Build a unique managed-folder path for a raw uploaded file."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return f"{upload_session_id}/{conversation_id}/{timestamp}_{filename}"


def index_uploaded_files_with_report(
    uploaded_files,
    chunk_size: int = UPLOAD_CHUNK_SIZE,
    chunk_overlap: int = UPLOAD_CHUNK_OVERLAP,
    upload_session_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    user_profile: Optional[str] = None,
    save_raw: bool = True,
) -> Dict[str, Any]:
    """
    Validate, save, parse, chunk, and index uploaded files.
    Returns a detailed report suitable for UI and session tracking.
    """
    project, _, _, _ = get_project_kb_vectorstore_llm()

    upload_session_id = upload_session_id or "default_upload_session"
    conversation_id = conversation_id or "unknown_conversation"
    indexed_at = datetime.now().isoformat()

    report: Dict[str, Any] = {
        "upload_session_id": upload_session_id,
        "conversation_id": conversation_id,
        "indexed_at": indexed_at,
        "files": [],
        "docs_count": 0,
        "chunks_count": 0,
        "saved_count": 0,
        "indexed_file_count": 0,
        "rejected_count": 0,
    }

    raw_documents: List[Document] = []

    for uploaded_file in uploaded_files:
        validation = validate_uploaded_file(uploaded_file)
        file_report = {
            **validation,
            "saved_raw": False,
            "raw_folder_id": UPLOAD_RAW_FOLDER_ID,
            "raw_path": "",
            "docs_count": 0,
            "chunks_count": 0,
            "indexed": False,
            "status": "rejected" if not validation["valid"] else "pending",
        }

        if not validation["valid"]:
            report["rejected_count"] += 1
            report["files"].append(file_report)
            continue

        if save_raw:
            try:
                raw_path = _upload_target_path(
                    upload_session_id,
                    conversation_id,
                    validation["filename"],
                )
                save_file_to_dss(uploaded_file, UPLOAD_RAW_FOLDER_ID, raw_path)
                file_report["saved_raw"] = True
                file_report["raw_path"] = raw_path
                report["saved_count"] += 1
            except Exception as exc:
                # Raw persistence is non-blocking: warn but still index the file
                file_report["errors"].append(f"Raw DSS save failed (indexing continues): {exc}")

        try:
            loaded = load_any(uploaded_file)
        except Exception as exc:
            file_report["status"] = "parse_failed"
            file_report["errors"].append(str(exc))
            report["rejected_count"] += 1
            report["files"].append(file_report)
            continue

        if not loaded:
            file_report["status"] = "parse_failed"
            file_report["errors"].append("No text could be extracted from this file.")
            report["rejected_count"] += 1
            report["files"].append(file_report)
            continue

        for doc in loaded:
            doc.metadata = dict(getattr(doc, "metadata", {}) or {})
            doc.metadata.update({
                "source": validation["filename"],
                "file": validation["filename"],
                "upload_session_id": upload_session_id,
                "conversation_id": conversation_id,
                "user_profile": user_profile or "",
                "indexed_at": indexed_at,
                "raw_folder_id": UPLOAD_RAW_FOLDER_ID,
                "raw_path": file_report["raw_path"],
                "upload_scope": "recent_upload",
            })

        file_report["docs_count"] = len(loaded)
        raw_documents.extend(loaded)
        report["docs_count"] += len(loaded)
        file_report["status"] = "loaded"
        report["files"].append(file_report)

    if not raw_documents:
        return report

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    chunks = splitter.split_documents(raw_documents)

    for chunk in chunks:
        chunk.metadata = dict(getattr(chunk, "metadata", {}) or {})
        chunk.metadata.setdefault("upload_session_id", upload_session_id)
        chunk.metadata.setdefault("conversation_id", conversation_id)
        chunk.metadata.setdefault("upload_scope", "recent_upload")

    try:
        kb_core = project.get_knowledge_bank(KB_ID).as_core_knowledge_bank()
        with kb_core.get_writer() as writer:
            writer.as_langchain_vectorstore().add_documents(chunks)
    except Exception as exc:
        report["indexing_error"] = str(exc)
        for file_report in report["files"]:
            if file_report["status"] == "loaded":
                file_report["status"] = "index_failed"
                file_report["errors"].append(f"Knowledge Bank indexing failed: {exc}")
                report["rejected_count"] += 1
        return report

    report["chunks_count"] = len(chunks)

    chunks_by_file: Dict[str, int] = {}
    for chunk in chunks:
        source = chunk.metadata.get("source", "")
        chunks_by_file[source] = chunks_by_file.get(source, 0) + 1

    for file_report in report["files"]:
        if file_report["status"] == "loaded":
            file_report["chunks_count"] = chunks_by_file.get(file_report["filename"], 0)
            file_report["indexed"] = file_report["chunks_count"] > 0
            file_report["status"] = "indexed" if file_report["indexed"] else "chunk_failed"
            if file_report["indexed"]:
                report["indexed_file_count"] += 1

    return report


def index_uploaded_files(
    uploaded_files,
    chunk_size: int = UPLOAD_CHUNK_SIZE,
    chunk_overlap: int = UPLOAD_CHUNK_OVERLAP,
) -> Tuple[int, int]:
    """
    Index uploaded files into the configured Dataiku Knowledge Bank.
    """
    report = index_uploaded_files_with_report(
        uploaded_files,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    return int(report.get("docs_count", 0)), int(report.get("chunks_count", 0))
