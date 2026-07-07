"""
Local Streamlit launcher.

This lets the UI be previewed outside Dataiku DSS. Live SQL execution,
Knowledge Bank retrieval and upload indexing still require the DSS runtime.
"""

from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from rag.ui import run_app


run_app()
