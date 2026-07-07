"""
Génération de la réponse finale.

Ce module reçoit :
- La mémoire de conversation récente
- Les résumés textuels des résultats SQL
- Les documents de la Knowledge Bank
et demande au LLM de produire une réponse métier cohérente.

La génération évite les chaînes complexes de LangChain pour rester
compatible avec DSS14 et utilise une invocation directe des prompts.
"""

from __future__ import annotations

from typing import Dict, Any, Optional

from langchain_core.prompts import ChatPromptTemplate

from .config import ANSWER_SYSTEM_PROMPT
from .memory_store import memory_as_prompt_block


MAX_DOC_CONTEXT_CHARS = 24000
MAX_SINGLE_DOC_CHARS = 6000


def _short_source_label(doc, idx: int) -> str:
    """Build a compact source heading from document metadata."""
    metadata = dict(getattr(doc, "metadata", {}) or {})
    source = metadata.get("source") or metadata.get("file") or metadata.get("table")
    if source:
        return f"Source {idx}: {source}"
    return f"Source {idx}"


def _truncate_text(text: str, max_chars: int) -> str:
    """Trim long context blocks while making truncation explicit."""
    text = str(text or "").strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n[Context truncated]"


def _docs_to_context(docs, max_chars: int = MAX_DOC_CONTEXT_CHARS) -> str:
    """
    Convertit une liste de documents en contexte textuel.

    Args:
        docs: Liste d'objets Document ou chaînes de caractères

    Returns:
        Contexte textuel concaténé, ou message par défaut si vide
    """
    if not docs:
        return "No context."

    blocks = []
    used = 0
    for idx, doc in enumerate(docs, start=1):
        content = _truncate_text(getattr(doc, "page_content", str(doc)), MAX_SINGLE_DOC_CHARS)
        block = f"{_short_source_label(doc, idx)}\n{content}"
        if used + len(block) > max_chars:
            remaining = max_chars - used
            if remaining > 500:
                blocks.append(_truncate_text(block, remaining))
            else:
                blocks.append("[Additional context omitted because the prompt budget was reached.]")
            break
        blocks.append(block)
        used += len(block)

    return "\n\n".join(blocks) if blocks else "No context."


def generate_answer(
    question: str,
    route_info: Dict[str, Any],
    sql_docs=None,
    kb_docs=None,
    llm=None,
    active_prompt: Optional[str] = None,
) -> str:
    """
    Génère la réponse finale à partir du contexte SQL et KB préparé.

    Contrairement aux approches classiques, cette fonction n'utilise pas
    create_stuff_documents_chain car :
    - Les documents SQL et KB sont déjà transformés en blocs de contexte explicites
    - La compatibilité DSS14 est meilleure avec l'invocation directe de prompt

    Args:
        question: La question originale de l'utilisateur
        route_info: Informations sur le routage choisi
        sql_docs: Documents résumant les résultats SQL
        kb_docs: Documents récupérés de la Knowledge Bank
        llm: Instance du modèle de langage

    Returns:
        Réponse générée par le LLM, ou résumé basique si pas de LLM
    """
    if llm is None:
        # Fallback sans LLM : résumé basique des contextes disponibles
        combined = []
        if sql_docs:
            combined.append("Structured SQL data was found.")
        if kb_docs:
            combined.append("Knowledge Bank context was found.")
        if not combined:
            combined.append("No context found.")
        return " ".join(combined)

    # Récupération de la mémoire de conversation
    memory_block = memory_as_prompt_block()
    # Conversion des documents SQL en contexte
    sql_block = _docs_to_context(sql_docs)
    # Conversion des documents KB en contexte
    kb_block = _docs_to_context(kb_docs)
    # Informations sur le routage (formatted string, not raw dict repr)
    route_block = (
        f"route={route_info.get('route', '?')} | "
        f"tables={route_info.get('tables', [])} | "
        f"export={route_info.get('export_requested', False)}"
    )
    business_instructions = (active_prompt or "").strip() or "No additional business instructions."

    # Construction du prompt de chat avec tous les contextes
    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                ANSWER_SYSTEM_PROMPT
                + "\n\nAdditional business instructions:\n{business_instructions}"
                + "\n\nRecent memory:\n{memory_block}"
                + "\n\nRoute:\n{route_block}"
                + "\n\nStructured SQL context:\n{sql_block}"
                + "\n\nDocument context:\n{kb_block}"
                + "\n\nResponse requirements:"
                + "\n- Answer in the same language as the user question."
                + "\n- Use simple business wording for the Parts & Overhaul team."
                + "\n- Do not mention internal technical steps unless the user asks."
                + "\n- Prefer this structure when useful: short answer, key details, source used, limits."
                + "\n- If SQL context contains an error, explain the error and do not invent a result."
                + "\n- If SQL rows are present, use the values shown in the SQL context."
                + "\n- If document context is weak or empty, say what is missing."
                + "\n- Mention the source type in plain language: business data, Knowledge Bank documents, uploaded documents, or both."
            ),
            ("human", "{question}"),
        ]
    )

    # Création et invocation de la chaîne
    chain = prompt | llm
    try:
        result = chain.invoke(
            {
                "memory_block": memory_block,
                "business_instructions": business_instructions,
                "route_block": route_block,
                "sql_block": sql_block,
                "kb_block": kb_block,
                "question": question,
            }
        )
    except Exception as exc:
        return (
            "I was unable to generate a response at this time. "
            "Please try again in a moment. "
            f"({type(exc).__name__})"
        )

    # Extraction du contenu de la réponse
    if hasattr(result, "content"):
        return str(result.content)
    return str(result)
