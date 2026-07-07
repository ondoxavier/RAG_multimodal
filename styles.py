"""
Small Streamlit UI styling helpers.
"""

import streamlit as st


def inject_css() -> None:
    """Inject restrained brand styling for the Streamlit interface."""
    st.markdown(
        """
        <style>
            :root {
                --brand-white: #FFFFFF;
                --brand-ink: #1e3246;   /* votre couleur #1e3246 */
                --brand-panel: #E6E6F0;
                --brand-red: #DC3223;
                --brand-blue: #2850F0;
                --brand-green: #78C86E;
                --brand-purple: #9646DC;
                --brand-taupe: #9B875F;
                --brand-navy: #142846;
                --brand-border: rgba(30, 50, 70, 0.16);
                --brand-muted: rgba(30, 50, 70, 0.66);
            }

            html, body, [data-testid="stAppViewContainer"] {
                background: var(--brand-white);
                color: var(--brand-ink);
            }

            .block-container {
                padding-top: 1.15rem;
                padding-bottom: 1rem;
                max-width: 1480px;
            }

            h1, h2, h3, h4, h5, h6,
            [data-testid="stMarkdownContainer"] strong {
                color: var(--brand-ink);
                letter-spacing: 0;
            }

            a {
                color: var(--brand-blue);
            }

            ::selection {
                background: rgba(40, 80, 240, 0.18);
            }

            [data-testid="stSidebar"] {
                background: var(--brand-navy);
                border-right: 1px solid rgba(255, 255, 255, 0.12);
            }

            [data-testid="stSidebar"] * {
                color: rgba(255, 255, 255, 0.94);
            }

            [data-testid="stSidebar"] h1,
            [data-testid="stSidebar"] h2,
            [data-testid="stSidebar"] h3 {
                color: var(--brand-white);
            }

            [data-testid="stSidebar"] h1 {
                margin-bottom: 0;
            }

            [data-testid="stSidebar"] img {
                background: var(--brand-white);
                border-radius: 6px;
                padding: 0.35rem;
                margin-bottom: 0.5rem;
            }

            [data-testid="stSidebar"] h2,
            [data-testid="stSidebar"] h3 {
                font-size: 1rem;
                margin-top: 0.5rem;
            }

            [data-testid="stSidebar"] small,
            [data-testid="stSidebar"] [data-testid="stCaptionContainer"] {
                color: rgba(255, 255, 255, 0.72);
            }

            [data-testid="stSidebar"] hr {
                border-color: rgba(255, 255, 255, 0.16);
                margin: 0.9rem 0;
            }

            [data-testid="stSidebar"] [data-testid="stExpander"] {
                background: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px;
            }

            [data-testid="stSidebar"] [data-testid="stExpander"] summary {
                color: var(--brand-white);
                font-weight: 600;
            }

            [data-testid="stSidebar"] [data-testid="stSelectbox"] label,
            [data-testid="stSidebar"] [data-testid="stSlider"] label,
            [data-testid="stSidebar"] [data-testid="stFileUploader"] label,
            [data-testid="stSidebar"] [data-testid="stCheckbox"] label {
                color: rgba(255, 255, 255, 0.9);
            }

            [data-testid="stSidebar"] input,
            [data-testid="stSidebar"] textarea,
            [data-testid="stSidebar"] [data-baseweb="select"] > div {
                background: var(--brand-white);
                color: var(--brand-ink);
                border-color: rgba(255, 255, 255, 0.26);
            }

            [data-testid="stSidebar"] [data-baseweb="select"] span,
            [data-testid="stSidebar"] [data-baseweb="select"] div {
                color: var(--brand-ink);
            }

            [data-testid="stButton"] button,
            [data-testid="stDownloadButton"] button,
            [data-testid="stFormSubmitButton"] button {
                border-radius: 6px;
                border: 1px solid rgba(40, 80, 240, 0.42);
                color: var(--brand-blue);
            }

            [data-testid="stButton"] button:hover,
            [data-testid="stDownloadButton"] button:hover,
            [data-testid="stFormSubmitButton"] button:hover {
                border-color: var(--brand-blue);
                color: var(--brand-white);
                background: var(--brand-blue);
            }

            [data-testid="stSidebar"] [data-testid="stButton"] button,
            [data-testid="stSidebar"] [data-testid="stDownloadButton"] button {
                background: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.22);
                color: var(--brand-white);
            }

            [data-testid="stSidebar"] [data-testid="stButton"] button:hover,
            [data-testid="stSidebar"] [data-testid="stDownloadButton"] button:hover {
                background: var(--brand-blue);
                border-color: var(--brand-blue);
                color: var(--brand-white);
            }

            [data-testid="stChatMessage"] {
                border-radius: 8px;
                border: 1px solid var(--brand-border);
                box-shadow: none;
            }

            [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
                background: rgba(230, 230, 240, 0.56);
            }

            [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) {
                background: var(--brand-white);
            }

            [data-testid="column"]:has(.rag-chat-panel-marker) {
                background: rgba(230, 230, 240, 0.34);
                border: 1px solid rgba(30, 50, 70, 0.12);
                border-radius: 8px;
                padding: 0.85rem;
            }

            [data-testid="column"]:has(.rag-sources-panel-marker) {
                background: rgba(40, 80, 240, 0.045);
                border: 1px solid rgba(40, 80, 240, 0.18);
                border-radius: 8px;
                padding: 0.85rem;
            }

            [data-testid="column"]:has(.rag-chat-panel-marker) h3,
            [data-testid="column"]:has(.rag-sources-panel-marker) h3 {
                margin-top: 0;
            }

            .rag-chat-panel-marker,
            .rag-sources-panel-marker {
                display: none;
            }

            [data-testid="stMetric"] {
                background: rgba(230, 230, 240, 0.35);
                border: 1px solid var(--brand-border);
                border-radius: 8px;
                padding: 0.75rem;
            }

            [data-testid="stDataFrame"],
            [data-testid="stTable"] {
                border: 1px solid var(--brand-border);
                border-radius: 8px;
                overflow: hidden;
            }

            [data-testid="stExpander"] {
                border-color: var(--brand-border);
                border-radius: 8px;
            }

            [data-testid="stExpander"] summary:hover {
                color: var(--brand-blue);
            }

            .stAlert {
                border-radius: 8px;
                border: 1px solid var(--brand-border);
                background: rgba(230, 230, 240, 0.42);
                color: var(--brand-ink);
            }

            [data-testid="stAlertSuccess"] {
                border-left: 4px solid var(--brand-green);
            }

            [data-testid="stAlertError"] {
                border-left: 4px solid var(--brand-red);
            }

            [data-testid="stAlertInfo"] {
                border-left: 4px solid var(--brand-blue);
            }

            [data-testid="stAlertWarning"] {
                border-left: 4px solid var(--brand-taupe);
            }

            .small-muted {
                color: var(--brand-muted);
                font-size: 0.85rem;
            }

            .sql-box {
                background: var(--brand-navy);
                color: var(--brand-panel);
                padding: 0.85rem;
                border-radius: 8px;
                font-family: monospace;
                white-space: pre-wrap;
            }

            code, pre {
                border-radius: 8px;
            }

            /* ===========================
               File Uploader (dropzone) — Sidebar
               Teinte #1e3246 (var(--brand-ink))
            ============================ */
            [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] {
                background: var(--brand-ink) !important;                  /* Fond #1e3246 */
                color: rgba(255, 255, 255, 0.96) !important;               /* Texte clair */
                border: 1px dashed rgba(255, 255, 255, 0.35) !important;   /* Bordure pointillée */
                border-radius: 10px !important;
            }

            [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"]:hover {
                border-color: rgba(255, 255, 255, 0.7) !important;
            }

            [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] * {
                color: rgba(255, 255, 255, 0.96) !important;               /* Texte/icônes internes */
            }

            /* Bouton "Browse files" */
            [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] button {
                background: rgba(255, 255, 255, 0.10) !important;
                color: #fff !important;
                border: 1px solid rgba(255, 255, 255, 0.35) !important;
                border-radius: 8px !important;
            }

            [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] button:hover {
                background: #fff !important;
                color: var(--brand-ink) !important;
                border-color: #fff !important;
            }

            /* Légende "Limit … • CSV, …" sous la dropzone dans la sidebar */
            [data-testid="stSidebar"] [data-testid="stFileUploader"] [data-testid="stCaptionContainer"],
            [data-testid="stSidebar"] [data-testid="stFileUploader"] small {
                color: rgba(255, 255, 255, 0.85) !important;
            }

            /* ===========================
               Optionnel: appliquer la teinte en dehors de la sidebar.
               Décommentez le bloc ci-dessous si nécessaire.
            ============================ */
            /*
            [data-testid="stFileUploaderDropzone"] {
                background: var(--brand-ink) !important;
                color: rgba(255, 255, 255, 0.96) !important;
                border: 1px dashed rgba(30, 50, 70, 0.35) !important;
                border-radius: 10px !important;
            }
            [data-testid="stFileUploaderDropzone"] * {
                color: rgba(255, 255, 255, 0.96) !important;
            }
            [data-testid="stFileUploaderDropzone"] button {
                background: rgba(255, 255, 255, 0.10) !important;
                color: #fff !important;
                border: 1px solid rgba(255, 255, 255, 0.35) !important;
                border-radius: 8px !important;
            }
            [data-testid="stFileUploader"] [data-testid="stCaptionContainer"],
            [data-testid="stFileUploader"] small {
                color: rgba(30, 50, 70, 0.75) !important;
            }
            */
        </style>
        """,
        unsafe_allow_html=True,
    )


def hr() -> None:
    """Render a horizontal separator."""
    st.markdown("---")