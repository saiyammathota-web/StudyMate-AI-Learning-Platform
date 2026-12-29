"""AI PDF Chatbot blueprint with persistent chat history, sources, and follow-ups."""
import json

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import fetch_all, fetch_one, insert, update
from ..security import clean_str, login_required, parse_int, record_activity, wants_json
from ..services.ai_service import AIUnavailableError, get_ai_service
from ..services.document_chunks import get_owned_document
from ..services.export_service import render_markdown_html
from ..services.retrieval import retrieve_relevant_chunks

bp = Blueprint("chat", __name__, url_prefix="/chat")


def _owned_session_or_404(session_id):
    s = fetch_one(
        """SELECT cs.*, d.title AS document_title, d.page_count AS document_pages, d.file_path AS document_file_path
           FROM chat_sessions cs LEFT JOIN documents d ON d.id = cs.document_id
           WHERE cs.id = %s AND cs.user_id = %s""",
        (session_id, g.user["id"]),
    )
    if not s:
        abort(404)
    return s


def _session_summaries(user_id):
    return fetch_all(
        """SELECT cs.id, cs.title, cs.subject, cs.document_id, cs.updated_at, cs.created_at,
                  d.title AS document_title,
                  (SELECT COUNT(*) FROM chat_messages cm WHERE cm.session_id = cs.id) AS message_count
           FROM chat_sessions cs LEFT JOIN documents d ON d.id = cs.document_id
           WHERE cs.user_id = %s ORDER BY cs.updated_at DESC, cs.id DESC LIMIT 50""",
        (user_id,),
    )


@bp.get("/")
@login_required
def index():
    docs = fetch_all("SELECT id, title, subject, page_count FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC", (g.user["id"],))
    sessions = _session_summaries(g.user["id"])
    selected_doc = parse_int(request.args.get("document_id"), 0, min_val=0)
    return render_template("chat/index.html", documents=docs, sessions=sessions, selected_doc=selected_doc)


@bp.post("/new")
@login_required
def create_session():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    doc_raw = payload.get("document_id", "all")
    subject = clean_str(payload.get("subject"), 120, None) or None
    custom_title = clean_str(payload.get("title"), 200, None) or None

    doc_id = None
    if doc_raw not in ("all", "", None, "0"):
        did = parse_int(doc_raw, 0)
        if did <= 0 or not get_owned_document(did, g.user["id"]):
            msg = "The selected PDF was not found in your library."
            if wants_json():
                return jsonify({"ok": False, "error": msg}), 404
            flash(msg, "danger")
            return redirect(url_for("chat.index"))
        doc_id = did

    if not doc_id and subject:
        # Verify subject belongs to user
        subj_row = fetch_one("SELECT id FROM documents WHERE subject = %s AND user_id = %s LIMIT 1", (subject, g.user["id"]))
        if not subj_row:
            subject = None

    title = custom_title or "New Study Chat"
    session_id = insert(
        "INSERT INTO chat_sessions (user_id, document_id, title, subject) VALUES (%s, %s, %s, %s)",
        (g.user["id"], doc_id, title, subject if not doc_id else None),
    )
    if wants_json():
        return jsonify({"ok": True, "session_id": session_id, "redirect_url": url_for("chat.view_session", session_id=session_id)}), 201
    return redirect(url_for("chat.view_session", session_id=session_id))


@bp.get("/<int:session_id>")
@login_required
def view_session(session_id):
    s = _owned_session_or_404(session_id)
    messages = fetch_all(
        "SELECT id, role, content, sources, model_used, created_at FROM chat_messages WHERE session_id = %s ORDER BY id ASC",
        (session_id,),
    )
    parsed_messages = []
    for m in messages:
        sources = []
        if m["sources"]:
            try:
                sources = json.loads(m["sources"]) if isinstance(m["sources"], str) else m["sources"]
            except (ValueError, TypeError):
                sources = []
        parsed_messages.append({
            **m,
            "sources": sources or [],
            "content_html": render_markdown_html(m["content"]) if m["role"] == "assistant" else None,
        })

    docs = fetch_all("SELECT id, title, subject FROM documents WHERE user_id = %s ORDER BY title", (g.user["id"],))
    sessions = _session_summaries(g.user["id"])
    return render_template("chat/session.html", chat=s, messages=parsed_messages, documents=docs, sessions=sessions)


def _fetch_scope_chunks_for_retrieval(s, user_id, question, history):
    """Fetch relevant candidate chunks for the session's PDF/subject/all scope."""
    base_cols = (
        "dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, dc.char_count, "
        "d.title AS document_title, d.subject AS document_subject"
    )
    where = ["d.user_id = %s"]
    params = [user_id]
    if s["document_id"]:
        where.append("dc.document_id = %s")
        params.append(s["document_id"])
    elif s.get("subject"):
        where.append("d.subject = %s")
        params.append(s["subject"])

    where_sql = " AND ".join(where)
    count_row = fetch_one(
        f"SELECT COUNT(*) AS c FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE {where_sql}",
        params,
    )
    total = int(count_row["c"] or 0)
    if total == 0:
        return []

    if total <= 500:
        all_chunks = fetch_all(
            f"SELECT {base_cols} FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE {where_sql} ORDER BY dc.chunk_index ASC",
            params,
        )
        selected = retrieve_relevant_chunks(all_chunks, question, history=history, top_k=6)
        return selected or all_chunks[:4]

    # Large scope: SQL pre-filter by up to 4 keywords plus opening chunks
    from ..services.retrieval import tokenize

    kws = tokenize(question)[:4]
    pool = []
    if kws:
        like_clauses = " OR ".join(["LOCATE(%s, LOWER(dc.content)) > 0"] * len(kws))
        pool = fetch_all(
            f"SELECT {base_cols} FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE {where_sql} AND ({like_clauses}) ORDER BY dc.id ASC LIMIT 400",
            [*params, *[k.lower() for k in kws]],
        )
    early = fetch_all(
        f"SELECT {base_cols} FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE {where_sql} AND dc.chunk_index < 2 ORDER BY dc.id ASC LIMIT 80",
        params,
    )
    dedup = {c["id"]: c for c in (pool + early)}
    selected = retrieve_relevant_chunks(list(dedup.values()), question, history=history, top_k=6)
    return selected or list(dedup.values())[:4]


@bp.post("/<int:session_id>/send")
@login_required
def send_message(session_id):
    s = _owned_session_or_404(session_id)

    data = request.get_json(silent=True) or {}
    message = data.get("message") if isinstance(data, dict) else None
    if message is None:
        message = request.form.get("message")
    message = (message or "").strip()

    if not message:
        msg = "Please type a question to send."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("chat.view_session", session_id=session_id))

    if len(message) > 2000:
        msg = "Your message is too long (maximum 2,000 characters)."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "danger")
        return redirect(url_for("chat.view_session", session_id=session_id))

    # History BEFORE saving current user message so follow-up context is clean
    history_rows = fetch_all(
        "SELECT role, content FROM chat_messages WHERE session_id = %s ORDER BY id DESC LIMIT 10",
        (session_id,),
    )
    history = list(reversed(history_rows))

    selected_chunks = _fetch_scope_chunks_for_retrieval(s, g.user["id"], message, history)

    # Persist user question immediately
    user_msg_id = insert(
        "INSERT INTO chat_messages (session_id, user_id, role, content) VALUES (%s, %s, 'user', %s)",
        (session_id, g.user["id"], message),
    )

    try:
        ai = get_ai_service()
        answer_text, model_used, sources = ai.chat_answer(message, selected_chunks, history=history)
    except AIUnavailableError as exc:
        msg = f"AI service is unavailable right now: {exc}"
        if wants_json():
            return jsonify({"ok": False, "error": msg, "user_message_id": user_msg_id}), 503
        flash(msg, "danger")
        return redirect(url_for("chat.view_session", session_id=session_id))
    except Exception as exc:
        current_app.logger.exception("Unexpected AI chat failure: %s", exc)
        msg = "An unexpected error occurred while generating an answer. Please try again."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 500
        flash(msg, "danger")
        return redirect(url_for("chat.view_session", session_id=session_id))

    sources = sources or []
    assistant_id = insert(
        "INSERT INTO chat_messages (session_id, user_id, role, content, sources, model_used) VALUES (%s, %s, 'assistant', %s, %s, %s)",
        (session_id, g.user["id"], answer_text, json.dumps(sources), model_used),
    )

    # Update session title on first question & bump updated_at
    new_title = s["title"]
    if s["title"] in ("New Study Chat", "New Chat") or not s["title"]:
        new_title = clean_str(message, 60)
        if len(message) > 60:
            new_title = clean_str(message[:57], 57) + "..."
    update("UPDATE chat_sessions SET title = %s, updated_at = NOW() WHERE id = %s", (new_title, session_id))
    record_activity("chat_question", f"Asked AI tutor: {clean_str(message, 90)}", user_id=g.user["id"])

    if wants_json():
        return jsonify({
            "ok": True,
            "session_id": session_id,
            "title": new_title,
            "user_message": {"id": user_msg_id, "content": message},
            "assistant_message": {
                "id": assistant_id,
                "content_html": render_markdown_html(answer_text),
                "sources": sources,
                "model_used": model_used,
                "is_fallback": model_used.startswith("local-"),
            },
        }), 200

    return redirect(url_for("chat.view_session", session_id=session_id))


@bp.post("/<int:session_id>/delete")
@login_required
def delete_session(session_id):
    _owned_session_or_404(session_id)
    update("DELETE FROM chat_sessions WHERE id = %s AND user_id = %s", (session_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True})
    flash("Chat conversation deleted.", "success")
    return redirect(url_for("chat.index"))


@bp.post("/<int:session_id>/rename")
@login_required
def rename_session(session_id):
    _owned_session_or_404(session_id)
    title = clean_str(request.form.get("title") or (request.get_json(silent=True) or {}).get("title"), 200)
    if not title:
        msg = "Chat title cannot be empty."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
    else:
        update("UPDATE chat_sessions SET title = %s WHERE id = %s", (title, session_id))
        if wants_json():
            return jsonify({"ok": True, "title": title})
        flash("Chat renamed.", "success")
    return redirect(url_for("chat.view_session", session_id=session_id))
