"""Tests for upload parsing into LangChain-compatible documents."""

from io import BytesIO
import pathlib
import sys

import pandas as pd


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from rag.loaders import load_any


class UploadedFile(BytesIO):
    """Minimal Streamlit-like uploaded file used by loader tests."""

    def __init__(self, name, payload):
        """Store name and size attributes expected by upload helpers."""
        super().__init__(payload)
        self.name = name
        self.size = len(payload)


def test_csv_upload_is_converted_to_tabular_documents():
    """CSV uploads should become searchable row-group documents."""
    payload = b"supplier,amount\nABC,10\nDEF,20\n"
    uploaded = UploadedFile("suppliers.csv", payload)

    docs = load_any(uploaded)

    assert docs
    assert docs[0].metadata["type"] == "tabular_upload"
    assert docs[0].metadata["sheet_name"] == "csv"
    assert "supplier" in docs[0].page_content
    assert "ABC" in docs[0].page_content


def test_xlsx_upload_is_converted_to_tabular_documents():
    """Excel uploads should preserve sheet and row metadata."""
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame([{"supplier": "ABC", "amount": 10}]).to_excel(
            writer,
            index=False,
            sheet_name="PO",
        )
    uploaded = UploadedFile("suppliers.xlsx", buffer.getvalue())

    docs = load_any(uploaded)

    assert docs
    assert docs[0].metadata["type"] == "tabular_upload"
    assert docs[0].metadata["sheet_name"] == "PO"
    assert docs[0].metadata["row_start"] == 1
    assert "amount=10" in docs[0].page_content
