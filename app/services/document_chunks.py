"""Helpers to fetch owned document chunks for AI grounding and retrieval."""
from flask import current_app

from ..db import fetch_all, fetch_one
from ..security import parse_int
from .retrieval import retrieve_relevant_chunks, tokenize


def get_owned_document(doc_id, user_id):
    return fetch_one("SELECT * FROM documents WHERE id = %s AND user_id = %s", (doc_id, user_id))


def get_chunks_for_documents(doc_ids, user_id):
    """Fetch all chunks for explicitly owned document IDs."""
    clean_ids = []
    for d in doc_ids:
        n = parse_int(d, default=-1, min_val=1)
        if n > 0 and n not in clean_ids:
            clean_ids.append(n)
    if not clean_ids:
        return []
    placeholders = ", ".join(["%s"] * len(clean_ids))
    params = [*clean_ids, user_id]
    return fetch_all(
        f"""SELECT dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, dc.char_count,
                    d.title AS document_title, d.subject AS document_subject
             FROM document_chunks dc
             JOIN documents d ON d.id = dc.document_id
             WHERE dc.document_id IN ({placeholders}) AND d.user_id = %s
             ORDER BY dc.document_id ASC, dc.chunk_index ASC""",
        params,
    )


def sample_evenly(items, max_n):
    if max_n <= 0:
        return []
    if len(items) <= max_n:
        return list(items)
    if max_n == 1:
        return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (max_n - 1))] for i in range(max_n)]


def gather_context_chunks(user_id, document_id=None, topic=None, max_chunks=36, subject=None):
    """Fetch a representative, ownership-scoped set of chunks for AI generation.

    document_id can be an int ID, None/'all' (all user's documents), or a list of IDs.
    When topic is given, prioritizes topic-relevant chunks while keeping broad coverage.
    """
    doc_filter = None
    if document_id not in (None, "", "all", "ALL", 0):
        if isinstance(document_id, (list, tuple)):
            ids = [parse_int(d, 0, min_val=1) for d in document_id]
            ids = [i for i in ids if i > 0]
            doc_filter = ids if ids else None
        else:
            n = parse_int(document_id, default=0, min_val=0)
            if n > 0:
                doc_filter = [n]

    where_parts = ["d.user_id = %s"]
    params = [user_id]
    if doc_filter:
        placeholders = ", ".join(["%s"] * len(doc_filter))
        where_parts.append(f"dc.document_id IN ({placeholders})")
        params.extend(doc_filter)
    if subject:
        where_parts.append("d.subject = %s")
        params.append(subject)

    base_sql = f"""
        SELECT dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, dc.char_count,
               d.title AS document_title, d.subject AS document_subject
        FROM document_chunks dc
        JOIN documents d ON d.id = dc.document_id
        WHERE {' AND '.join(where_parts)}
    """

    # Count chunks in scope to choose optimal strategy
    count_row = fetch_one(
        f"SELECT COUNT(*) AS c FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE {' AND '.join(where_parts)}",
        params,
    )
    total = int(count_row["c"] or 0) if count_row else 0
    if total == 0:
        return []

    hard_cap = int(current_app.config.get("AI_MAX_CHUNK_POOL", 1200))
    topic_tokens = tokenize(topic or "")

    if total <= hard_cap:
        all_chunks = fetch_all(base_sql + " ORDER BY dc.document_id ASC, dc.chunk_index ASC LIMIT %s", [*params, hard_cap])
        if topic_tokens:
            relevant = retrieve_relevant_chunks(all_chunks, topic, top_k=min(max_chunks, 24))
            rel_ids = {c["id"] for c in relevant}
            breadth = sample_evenly(all_chunks, max_chunks // 2)
            merged = list(relevant)
            for b in breadth:
                if b["id"] not in rel_ids:
                    merged.append(b)
                    rel_ids.add(b["id"])
            merged = merged[:max_chunks]
            merged.sort(key=lambda c: (c["document_id"], c["chunk_index"]))
            return merged
        return sample_evenly(all_chunks, max_chunks)

    # Very large scope: pre-filter in SQL by top topic/query keywords + include earliest chunks per doc
    if topic_tokens:
        keywords = topic_tokens[:4]
        like_clauses = []
        like_params = []
        for kw in keywords:
            like_clauses.append("LOCATE(%s, LOWER(dc.content)) > 0")
            like_params.append(kw.lower())
        filtered_sql = base_sql + f" AND ({' OR '.join(like_clauses)}) ORDER BY dc.id ASC LIMIT 600"
        filtered = fetch_all(filtered_sql, [*params, *like_params])
        early_sql = base_sql + " AND dc.chunk_index < 3 ORDER BY dc.id ASC LIMIT 120"
        early = fetch_all(early_sql, params)
        pool = filtered + early
        dedup = {c["id"]: c for c in pool}
        return retrieve_relevant_chunks(list(dedup.values()), topic, top_k=max_chunks)

    # No topic on huge scope: sample across index space
    sampled = []
    steps = min(max_chunks, 30)
    for i in range(steps):
        offset = int(i * total / steps)
        chunk = fetch_all(base_sql + " ORDER BY dc.document_id ASC, dc.chunk_index ASC LIMIT 1 OFFSET %s", [*params, offset])
        if chunk:
            sampled.append(chunk[0])
    dedup = {c["id"]: c for c in sampled}
    out = list(dedup.values())
    out.sort(key=lambda c: (c["document_id"], c["chunk_index"]))
    return out
