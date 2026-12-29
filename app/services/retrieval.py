"""Keyword / TF-IDF style retrieval over stored document chunks (page-aware)."""
import math
import re
from collections import Counter

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "of", "to", "in", "on", "at", "for", "from",
    "by", "with", "as", "is", "are", "was", "were", "be", "been", "being", "this", "that", "these", "those",
    "it", "its", "into", "about", "can", "could", "should", "would", "will", "may", "might", "do", "does", "did",
    "what", "which", "who", "whom", "when", "where", "why", "how", "there", "here", "you", "your", "i", "we",
    "our", "they", "their", "them", "he", "she", "his", "her", "not", "no", "so", "than", "also", "some", "any",
    "each", "other", "more", "most", "such", "only", "same", "very", "have", "has", "had", "please", "me", "my",
    "explain", "tell", "give", "define", "describe", "pdf", "document",
}

SUMMARY_INTENT_WORDS = (
    "summarize", "summary", "overview", "main points", "key points", "what is this",
    "what is the document about", "outline", " gist", "overall",
)

FOLLOWUP_STARTS = (
    "it ", "its ", "this ", "that ", "those ", "these ", "they ", "them ", "why ", "how so",
    "can you elaborate", "elaborate", "explain more", "tell me more", "give me an example", "examples",
    "what about", "and what", "more details", "in detail", "simplify", "summarize that",
)


def tokenize(text):
    words = re.findall(r"[A-Za-z][A-Za-z0-9_+-]{1,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


def is_summary_intent(query):
    q = (query or "").lower()
    return any(k in q for k in SUMMARY_INTENT_WORDS)


def is_followup_like(question):
    q = (question or "").strip().lower()
    words = q.split()
    if len(words) <= 5:
        return True
    return any(q.startswith(p) for p in FOLLOWUP_STARTS)


def build_contextual_query(question, history):
    """Enrich short/pronoun follow-up questions with terms from prior user turns."""
    terms = [question or ""]
    if is_followup_like(question) and history:
        prev_user_msgs = [m["content"] for m in reversed(history) if m.get("role") == "user"][:2]
        # Exclude the current message if it is already saved in history
        prev_user_msgs = [m for m in prev_user_msgs if m.strip() != (question or "").strip()][:2]
        terms.extend(prev_user_msgs)
    return " ".join(terms)


def retrieve_relevant_chunks(chunks, query, history=None, top_k=6):
    """Rank chunks by TF-IDF-weighted keyword overlap.

    Each chunk dict must have: id, document_id, content, page_number (and optional title).
    Returns list of chunks annotated with '_score'.
    """
    if not chunks:
        return []

    contextual = build_contextual_query(query, history or [])
    q_tokens = tokenize(contextual)
    raw_q_tokens = tokenize(query)
    q_set = set(q_tokens)
    n_docs = len(chunks)

    # Document frequency across candidate chunks
    doc_freq = Counter()
    chunk_tokens = []
    for ch in chunks:
        toks = tokenize(ch["content"])
        chunk_tokens.append(toks)
        doc_freq.update(set(toks) & q_set)

    scores = []
    summary = is_summary_intent(query)
    q_lower = (query or "").strip().lower()

    for i, ch in enumerate(chunks):
        toks = chunk_tokens[i]
        tf = Counter(toks)
        text_lower = ch["content"].lower()
        score = 0.0

        for term in raw_q_tokens:
            if tf[term]:
                idf = math.log(1 + (n_docs / (1 + doc_freq[term])))
                score += (1 + math.log(tf[term])) * (idf ** 1.2)

        # Smaller credit for contextual follow-up terms
        for term in q_set - set(raw_q_tokens):
            if tf[term]:
                idf = math.log(1 + (n_docs / (1 + doc_freq[term])))
                score += 0.45 * (1 + math.log(tf[term])) * idf

        if q_lower and len(q_lower) >= 12 and q_lower in text_lower:
            score += 5.0

        # Boost matches in headings (early lines of chunk)
        head = ch["content"][:200].lower()
        head_hits = sum(1 for t in raw_q_tokens if t in head)
        score += head_hits * 1.2

        if summary:
            # Favor opening chunks and chunks with structured definition sentences
            score += 1.5 * (1 / (1 + ch.get("chunk_index", i) * 0.15))
            if " is " in text_lower or " are " in text_lower:
                score += 0.8

        scores.append((score, i, ch))

    if summary:
        ranked = [x for x in scores if x[0] > 0]
        ranked.sort(key=lambda x: (x[0], -x[2].get("chunk_index", 0)), reverse=True)
        selected = ranked[:top_k]
        selected.sort(key=lambda x: (x[2].get("document_id", 0), x[2].get("chunk_index", 0)))
        return [{**x[2], "_score": round(x[0], 3)} for x in selected]

    positive = [x for x in scores if x[0] > 0]
    positive.sort(key=lambda x: x[0], reverse=True)
    selected = positive[:top_k]
    selected.sort(key=lambda x: (x[2].get("document_id", 0), x[2].get("chunk_index", 0)))
    return [{**x[2], "_score": round(x[0], 3)} for x in selected]


def build_sources_payload(selected_chunks, snippet_len=200):
    """Create compact JSON-serializable source citations for chat messages."""
    sources = []
    seen = set()
    for ch in selected_chunks:
        key = (ch.get("document_id"), ch.get("id"))
        if key in seen:
            continue
        seen.add(key)
        content = " ".join(ch["content"].split())
        sources.append({
            "chunk_id": ch.get("id"),
            "document_id": ch.get("document_id"),
            "document_title": ch.get("document_title") or ch.get("title") or "Document",
            "page_number": ch.get("page_number"),
            "snippet": content[:snippet_len] + ("..." if len(content) > snippet_len else ""),
            "score": round(float(ch.get("_score", 0.0)), 2),
        })
    return sources
