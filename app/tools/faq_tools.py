"""FAQ search tool with audience privacy filtering and policy-version precedence."""

from __future__ import annotations

import math
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.auth import CallerContext
from app.errors import ToolCallError
from app.models import FAQ
from app.store import DataStore, normalize_whitespace
from app.tools import ToolRegistry, ToolSpec

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "there",
        "this",
        "to",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
        "you",
        "your",
    }
)

_SPELLING_CANONICAL = {
    "programme": "program",
    "programmes": "program",
    "programs": "program",
    "instalment": "installment",
    "instalments": "installment",
    "installments": "installment",
    "cancelled": "cancel",
    "cancelling": "cancel",
    "rescheduling": "reschedul",
    "rescheduled": "reschedul",
    "reschedule": "reschedul",
    "reschedules": "reschedul",
    "move": "reschedul",
    "moving": "reschedul",
    "postpone": "reschedul",
    "college": "university",
    "colleges": "university",
    "universities": "university",
    "absent": "miss",
    "misses": "miss",
    "missed": "miss",
    "holiday": "break",
    "holidays": "break",
    "vacation": "break",
}


class SearchFaqsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        description="Natural-language question or keywords to search in program FAQs.",
    )


def _stem_token(token: str) -> str:
    """Normalize common British/US spellings and light plural/verb suffixes."""
    if token in _SPELLING_CANONICAL:
        return _SPELLING_CANONICAL[token]
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ed"):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _tokenize_content(text: str) -> list[str]:
    """Extract normalized non-stopword tokens in order."""
    raw_tokens = re.findall(r"[a-z0-9]+", text.casefold())
    tokens: list[str] = []
    for raw in raw_tokens:
        if raw in _STOPWORDS:
            continue
        stemmed = _stem_token(raw)
        if stemmed and stemmed not in _STOPWORDS:
            tokens.append(stemmed)
    return tokens


def _eligible_faqs(store: DataStore, caller: CallerContext) -> list[FAQ]:
    """Filter out superseded FAQs and internal-only entries for non-coach callers."""
    allow_internal = caller.role == "coach"
    return [
        faq
        for faq in store.faqs
        if faq.superseded_by is None
        and (allow_internal or faq.audience == "all")
    ]


def _score_faq(
    faq: FAQ,
    normalized_query: str,
    query_tokens: list[str],
    idf: dict[str, float],
) -> float:
    q_tokens = set(_tokenize_content(faq.question))
    a_tokens = set(_tokenize_content(faq.answer))
    c_tokens = set(_tokenize_content(faq.category))
    all_doc_tokens = q_tokens | a_tokens | c_tokens

    unique_query = set(query_tokens)
    matched_tokens = unique_query & all_doc_tokens
    if not matched_tokens:
        return 0.0
    if len(unique_query) >= 3 and len(matched_tokens) < 2:
        return 0.0

    score = 0.0
    for tok in matched_tokens:
        weight = idf.get(tok, 1.0)
        if tok in q_tokens:
            score += 2.5 * weight
        elif tok in a_tokens:
            score += 1.2 * weight
        else:
            score += 0.8 * weight

    # Reward high query coverage in the question vs incidental single-word matches
    coverage = len(matched_tokens) / len(unique_query)
    question_coverage = len(unique_query & q_tokens) / len(unique_query)
    score += 2.0 * coverage + 2.5 * question_coverage

    # Strong boost if normalized query appears cleanly as a phrase in question or answer
    q_norm = normalize_whitespace(faq.question).casefold().rstrip("?.!")
    a_norm = normalize_whitespace(faq.answer).casefold()
    if normalized_query == q_norm:
        score += 10.0
    elif normalized_query in q_norm:
        score += 5.0
    elif normalized_query in a_norm:
        score += 2.5

    return score


def handle_search_faqs(
    store: DataStore,
    caller: CallerContext,
    args: SearchFaqsArgs,
) -> dict[str, Any]:
    cleaned_query = normalize_whitespace(args.query).casefold().rstrip("?.!")
    if not cleaned_query:
        raise ToolCallError("invalid_request", "query must be a non-empty string.")

    query_tokens = _tokenize_content(cleaned_query)
    if not query_tokens:
        return {"results": []}

    pool = _eligible_faqs(store, caller)
    if not pool:
        return {"results": []}

    # Compute IDF over the caller-eligible pool so internal entries never influence scores
    doc_freqs: dict[str, int] = {}
    for faq in pool:
        doc_tokens = set(_tokenize_content(f"{faq.question} {faq.answer} {faq.category}"))
        for tok in doc_tokens:
            doc_freqs[tok] = doc_freqs.get(tok, 0) + 1

    num_docs = len(pool)
    idf = {
        tok: math.log((num_docs + 1) / (df + 1)) + 1.0
        for tok, df in doc_freqs.items()
    }

    scored: list[tuple[float, FAQ]] = []
    for faq in pool:
        score = _score_faq(faq, cleaned_query, query_tokens, idf)
        if score > 0:
            scored.append((score, faq))

    if not scored:
        return {"results": []}

    scored.sort(key=lambda pair: (-pair[0], -pair[1].updated_at.toordinal(), pair[1].faq_id))
    top_score = scored[0][0]

    # Keep strong matches and filter out weak single-word tails when a strong match exists
    filtered = [
        faq
        for score, faq in scored
        if score >= top_score * 0.45
    ][:5]

    return {
        "results": [
            {
                "faq_id": faq.faq_id,
                "question": faq.question,
                "answer": faq.answer,
                "updated_at": faq.updated_at.isoformat(),
            }
            for faq in filtered
        ]
    }


def register_faq_tools(registry: ToolRegistry) -> None:
    """Register the FAQ search tool."""
    registry.register(
        ToolSpec(
            name="search_faqs",
            description=(
                "Search Alcovia program FAQs using keywords or a natural-language question "
                "(e.g., session duration, rescheduling policy, refunds, workshops, winter break, "
                "payments, pausing, university support). Automatically returns only the latest active "
                "policy versions and filters out internal-only entries for teens and parents. "
                "Returns `{results}` ordered by relevance (empty list when unsupported—never guess "
                "from outside the returned answers). Errors: `invalid_request` (blank query), "
                "`forbidden` (unauthenticated caller)."
            ),
            args_model=SearchFaqsArgs,
            handler=handle_search_faqs,
        )
    )
