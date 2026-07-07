"""
Document loaders for files uploaded from the Streamlit UI.

The indexing itself is handled by kb_retriever.index_uploaded_files().
This module only converts supported uploads into LangChain Documents with
clean text and useful source metadata.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import List

import pandas as pd
try:
    from langchain.docstore.document import Document
except Exception:
    from langchain_core.documents import Document

from .config import UPLOAD_TABULAR_CHUNK_ROWS, UPLOAD_TABULAR_MAX_ROWS_PER_SHEET


def clean_filename(filename: str) -> str:
    """Return a filesystem-safe display name for an uploaded file."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", filename or "uploaded_file")


def clean_text(text: str) -> str:
    """Remove control characters that can pollute chunks and prompts."""
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _safe_cell(value) -> str:
    """Convert a dataframe cell into compact text for indexing."""
    if pd.isna(value):
        return ""
    text = str(value).strip()
    return re.sub(r"\s+", " ", text)


def _dataframe_to_documents(
    df: pd.DataFrame,
    filename: str,
    sheet_name: str,
    chunk_rows: int = UPLOAD_TABULAR_CHUNK_ROWS,
    max_rows: int = UPLOAD_TABULAR_MAX_ROWS_PER_SHEET,
) -> List[Document]:
    """Convert a tabular sheet/dataframe into row-group documents."""
    if df is None or df.empty:
        return []

    df = df.copy().head(max_rows)
    df.columns = [str(col).strip() or f"column_{idx + 1}" for idx, col in enumerate(df.columns)]
    df = df.fillna("")

    columns = list(df.columns)
    docs: List[Document] = []

    for start in range(0, len(df), chunk_rows):
        end = min(start + chunk_rows, len(df))
        chunk = df.iloc[start:end]

        lines = [
            f"File: {filename}",
            f"Sheet: {sheet_name}",
            f"Rows: {start + 1}-{end}",
            f"Columns: {', '.join(columns)}",
            "Data:",
        ]

        for row_idx, row in chunk.iterrows():
            values = []
            for column in columns:
                cell = _safe_cell(row[column])
                if cell:
                    values.append(f"{column}={cell}")
            if values:
                lines.append(f"- row {int(row_idx) + 1}: " + " | ".join(values))

        content = clean_text("\n".join(lines))
        if not content:
            continue

        docs.append(
            Document(
                page_content=content,
                metadata={
                    "source": filename,
                    "file": filename,
                    "sheet_name": sheet_name,
                    "row_start": start + 1,
                    "row_end": end,
                    "columns": ", ".join(columns),
                    "type": "tabular_upload",
                },
            )
        )

    return docs


def _load_csv(path: str, filename: str) -> List[Document]:
    """Load a CSV upload into row-group documents."""
    read_attempts = [
        {"encoding": "utf-8-sig"},
        {"encoding": "utf-8"},
        {"encoding": "latin1"},
    ]
    last_error = None
    for kwargs in read_attempts:
        try:
            df = pd.read_csv(path, sep=None, engine="python", **kwargs)
            return _dataframe_to_documents(df, filename=filename, sheet_name="csv")
        except Exception as exc:
            last_error = exc

    raise ValueError(f"Unable to parse CSV file {filename}: {last_error}")


def _load_excel(path: str, filename: str) -> List[Document]:
    """Load an Excel upload into row-group documents, one stream per sheet."""
    suffix = Path(path).suffix.lower()
    # openpyxl handles .xlsx; xlrd (if installed) handles legacy .xls
    engine = "openpyxl" if suffix == ".xlsx" else None

    try:
        sheets = pd.read_excel(path, sheet_name=None, engine=engine)
    except Exception as exc:
        raise ValueError(f"Cannot open Excel file '{filename}': {exc}") from exc

    docs: List[Document] = []
    for sheet_name, df in sheets.items():
        try:
            docs.extend(
                _dataframe_to_documents(
                    df,
                    filename=filename,
                    sheet_name=str(sheet_name),
                )
            )
        except Exception:
            # Skip unreadable / merged-cell-heavy sheets without aborting others
            continue
    return docs


def _load_docx(path: str, filename: str) -> List[Document]:
    """
    Load a Word document using python-docx (already in the Dataiku env).
    Extracts paragraphs and table cells so no 'unstructured' package is needed.
    """
    try:
        import docx as _docx
    except ImportError as exc:
        raise ImportError(
            "python-docx is required to parse Word files. "
            "Run: pip install python-docx"
        ) from exc

    doc = _docx.Document(path)
    parts: List[str] = []

    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            parts.append(text)

    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(
                cell.text.strip() for cell in row.cells if cell.text.strip()
            )
            if row_text:
                parts.append(row_text)

    content = clean_text("\n".join(parts))
    if not content:
        return []
    return [
        Document(
            page_content=content,
            metadata={"source": filename, "file": filename, "type": "docx"},
        )
    ]


def _load_pptx(path: str, filename: str) -> List[Document]:
    """
    Load a PowerPoint file using python-pptx (already in the Dataiku env).
    One Document per slide with text shapes and speaker notes.
    No 'unstructured' package needed.
    """
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ImportError(
            "python-pptx is required to parse PowerPoint files. "
            "Run: pip install python-pptx"
        ) from exc

    prs = Presentation(path)
    docs: List[Document] = []

    for slide_num, slide in enumerate(prs.slides, 1):
        texts: List[str] = []

        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                texts.append(shape.text.strip())

        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                texts.append(f"[Notes: {notes}]")

        if texts:
            content = clean_text(
                f"File: {filename}\nSlide: {slide_num}\n" + "\n".join(texts)
            )
            docs.append(
                Document(
                    page_content=content,
                    metadata={
                        "source": filename,
                        "file": filename,
                        "slide": slide_num,
                        "type": "pptx",
                    },
                )
            )
    return docs


def _load_pdf(path: str) -> List[Document]:
    """Load a PDF using PyPDFLoader from langchain_community (pypdf already installed)."""
    from langchain_community.document_loaders import PyPDFLoader
    return PyPDFLoader(path).load()


def _load_html(path: str) -> List[Document]:
    """
    Load an HTML file using BSHTMLLoader (beautifulsoup4 + lxml already installed).
    No 'unstructured' package needed.
    """
    from langchain_community.document_loaders import BSHTMLLoader
    return BSHTMLLoader(path, open_encoding="utf-8").load()


def _load_from_path(path: str, suffix: str, filename: str = "uploaded_file") -> List[Document]:
    """Dispatch a temporary upload path to the correct document loader."""
    if suffix == ".csv":
        return _load_csv(path, filename)
    if suffix in {".xls", ".xlsx"}:
        return _load_excel(path, filename)
    if suffix == ".pdf":
        return _load_pdf(path)
    if suffix in {".txt", ".md"}:
        from langchain_community.document_loaders import TextLoader
        return TextLoader(path, encoding="utf-8").load()
    if suffix in {".docx", ".doc"}:
        return _load_docx(path, filename)
    if suffix in {".pptx", ".ppt"}:
        return _load_pptx(path, filename)
    if suffix in {".html", ".htm"}:
        return _load_html(path)
    # Unknown text-like format — try plain text as fallback
    from langchain_community.document_loaders import TextLoader
    return TextLoader(path, encoding="utf-8").load()


def load_any(uploaded_file) -> List[Document]:
    """
    Load a supported Streamlit upload into LangChain Documents.

    Supported formats: PDF, TXT, MD, DOC/DOCX, PPT/PPTX, HTML/HTM.
    Unsupported text-like files are tried with TextLoader.
    """
    filename = clean_filename(getattr(uploaded_file, "name", "uploaded_file"))
    suffix = Path(filename).suffix.lower()

    tmp_path = ""
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        uploaded_file.seek(0)
        tmp.write(uploaded_file.read())
        tmp_path = tmp.name

    try:
        docs = _load_from_path(tmp_path, suffix, filename=filename)
    except Exception as exc:
        # Propagate so callers can capture the actual error message
        raise ValueError(f"Failed to parse '{filename}': {exc}") from exc
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except Exception:
            pass
        try:
            uploaded_file.seek(0)
        except Exception:
            pass

    for doc in docs:
        doc.page_content = clean_text(getattr(doc, "page_content", ""))
        doc.metadata = dict(getattr(doc, "metadata", {}) or {})
        doc.metadata.setdefault("source", filename)
        doc.metadata.setdefault("file", filename)

    return docs


def save_files_to_dss(files, folder_id: str = "dppwP2oC") -> bool:
    """Optionally persist raw uploads to a Dataiku managed folder."""
    import dataiku
    import streamlit as st

    try:
        folder = dataiku.Folder(folder_id)
        for uploaded_file in files:
            uploaded_file.seek(0)
            folder.upload_stream(clean_filename(uploaded_file.name), uploaded_file)
        return True
    except Exception as exc:
        st.error(f"Erreur de sauvegarde dans le dossier DSS: {exc}")
        return False


def save_file_to_dss(uploaded_file, folder_id: str, target_path: str) -> bool:
    """Persist one raw upload to a Dataiku managed folder."""
    import dataiku

    folder = dataiku.Folder(folder_id)
    uploaded_file.seek(0)
    folder.upload_stream(target_path, uploaded_file)
    uploaded_file.seek(0)
    return True
