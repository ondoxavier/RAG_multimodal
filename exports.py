"""
Assistant de téléchargement Streamlit rétrocompatible pour l'export du chat.
"""

from __future__ import annotations

import streamlit as st

from .excel_exporter import build_chat_excel


def export_chat_to_excel(messages, last_sources, filename="alstom_rag_chat.xlsx"):
    """
    Exporte la conversation du chat vers un fichier Excel.

    Args:
        messages: Liste des messages de conversation
        last_sources: Sources de la dernière réponse
        filename: Nom du fichier Excel à créer
    """
    payload = build_chat_excel(messages, last_sources)
    st.download_button(
        "Download chat (Excel)",
        data=payload,
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
