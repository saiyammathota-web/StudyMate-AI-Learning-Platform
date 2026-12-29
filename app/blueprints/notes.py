"""AI Notes Generator blueprint (6 note types, download as PDF/MD/TXT)."""
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import Pagination, fetch_all, fetch_one, insert, update
from ..security import clean_str, login_required, normalize_enum, parse_int, record_activity, wants_json
from ..services.ai_service import AIUnavailableError, NOTES_TYPES, get_ai_service
from ..services.analytics import get_user_settings, log_study_time
from ..services.document_chunks import gather_context_chunks
from ..services.export_service import render_markdown_html, send_download

bp = Blueprint("notes", __name__, url_prefix="/notes")


@bp.get("/")
@login_required
def index():
    ntype = request.args.get("type", "").strip()
    if ntype and ntype not in NOTES_TYPES:
        ntype = ""
    q = clean_str(request.args.get("q"), 120)
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["user_id = %s"]
    params = [g.user["id"]]
    if ntype:
        where.append("notes_type = %s")
        params.append(ntype)
    if q:
        where.append("(LOCATE(%s, LOWER(title)) > 0 OR LOCATE(%s, LOWER(topic)) > 0 OR LOCATE(%s, LOWER(content)) > 0)")
        params.extend([q.lower(), q.lower(), q.lower()])
    where_sql = " AND ".join(where)

    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM generated_notes WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, current_app_per_page(), total)
    notes = fetch_all(
        f"SELECT * FROM generated_notes WHERE {where_sql} ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        [*params, pagination.per_page, pagination.offset],
    )
    type_counts_rows = fetch_all(
        "SELECT notes_type, COUNT(*) AS c FROM generated_notes WHERE user_id = %s GROUP BY notes_type",
        (g.user["id"],),
    )
    type_counts = {r["notes_type"]: int(r["c"]) for r in type_counts_rows}
    docs = fetch_all("SELECT id, title, subject FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC", (g.user["id"],))
    settings = get_user_settings(g.user["id"])
    default_type = settings["default_notes_type"] if settings else "short"

    return render_template(
        "notes/index.html",
        notes=notes,
        notes_types=NOTES_TYPES,
        type_counts=type_counts,
        documents=docs,
        selected_type=ntype,
        q=q,
        pagination=pagination,
        default_type=default_type,
    )


def current_app_per_page():
    from flask import current_app

    return current_app.config["ITEMS_PER_PAGE"]


def _owned_note_or_404(note_id):
    note = fetch_one(
        """SELECT gn.*, d.title AS document_title, d.subject AS document_subject
           FROM generated_notes gn LEFT JOIN documents d ON d.id = gn.document_id
           WHERE gn.id = %s AND gn.user_id = %s""",
        (note_id, g.user["id"]),
    )
    if not note:
        abort(404)
    return note


@bp.post("/generate")
@login_required
def generate():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}

    settings = get_user_settings(g.user["id"])
    default_type = settings["default_notes_type"] if settings else "short"
    ntype = normalize_enum(payload.get("notes_type") or payload.get("type"), NOTES_TYPES.keys(), default_type)
    doc_raw = payload.get("document_id", "all")
    topic = clean_str(payload.get("topic"), 220, None) or None
    subject = clean_str(payload.get("subject"), 120, None) or None
    custom_title = clean_str(payload.get("title"), 220, None) or None

    if not topic:
        # Allow topic-only notes by pulling user's chunks matching topic, otherwise reject gracefully
        pass

    chunks = gather_context_chunks(g.user["id"], document_id=doc_raw, topic=topic, max_chunks=40, subject=subject)
    if not chunks:
        msg = "No readable PDF text was found for this selection. Please upload a PDF first or choose a document with text."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("notes.index"))

    # Determine subject label from doc if not given
    doc_title_for_sub = chunks[0].get("document_title") or "Study Material"
    if not subject:
        subject = chunks[0].get("document_subject") or None

    doc_id_for_note = None
    if isinstance(doc_raw, int) or (str(doc_raw).isdigit() and int(doc_raw) > 0):
        doc_id_for_note = int(doc_raw)

    try:
        ai = get_ai_service()
        title, markdown_content, model_used = ai.generate_notes(ntype, chunks, topic=topic, subject=subject)
    except AIUnavailableError as exc:
        msg = f"Notes could not be generated right now: {exc}"
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 503
        flash(msg, "danger")
        return redirect(url_for("notes.index"))

    final_title = custom_title or title or f"{NOTES_TYPES[ntype]} Notes"
    note_id = insert(
        """INSERT INTO generated_notes (user_id, document_id, title, subject, topic, notes_type, content, model_used)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (g.user["id"], doc_id_for_note, final_title[:220], subject, topic, ntype, markdown_content, model_used),
    )
    record_activity("generate_notes", f"Generated {NOTES_TYPES[ntype]}: {clean_str(final_title, 70)}", user_id=g.user["id"])
    log_study_time(g.user["id"], 60, activity_type="notes", document_id=doc_id_for_note)

    if wants_json():
        return jsonify({
            "ok": True,
            "note_id": note_id,
            "title": final_title,
            "model_used": model_used,
            "is_fallback": model_used.startswith("local-"),
            "redirect_url": url_for("notes.detail", note_id=note_id),
        }), 201

    flash(f"Your {NOTES_TYPES[ntype].lower()} are ready!", "success")
    return redirect(url_for("notes.detail", note_id=note_id))


@bp.get("/<int:note_id>")
@login_required
def detail(note_id):
    note = _owned_note_or_404(note_id)
    content_html = render_markdown_html(note["content"])
    return render_template(
        "notes/detail.html",
        note=note,
        content_html=content_html,
        type_label=NOTES_TYPES.get(note["notes_type"], note["notes_type"]),
    )


@bp.post("/<int:note_id>/edit")
@login_required
def edit(note_id):
    _owned_note_or_404(note_id)
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    title = clean_str(payload.get("title"), 220)
    content = (payload.get("content") or "").strip()

    if not title or len(content) < 10:
        msg = "Title and note content (at least 10 characters) are required."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "danger")
        return redirect(url_for("notes.detail", note_id=note_id))

    update("UPDATE generated_notes SET title = %s, content = %s WHERE id = %s AND user_id = %s", (title, content, note_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True, "title": title})
    flash("Notes updated successfully.", "success")
    return redirect(url_for("notes.detail", note_id=note_id))


@bp.get("/<int:note_id>/download/<fmt>")
@bp.get("/<int:note_id>/export/<fmt>")
@login_required
def download(note_id, fmt):
    if fmt not in ("pdf", "md", "txt"):
        abort(404)
    note = _owned_note_or_404(note_id)
    subtitle = f"{NOTES_TYPES.get(note['notes_type'], note['notes_type'])} | Generated by StudyMate"
    if note.get("topic"):
        subtitle += f" | Topic: {note['topic']}"
    if note.get("document_title"):
        subtitle += f" | Source: {note['document_title']}"
    return send_download(note["title"], note["content"], fmt=fmt, subtitle=subtitle)


@bp.post("/<int:note_id>/delete")
@login_required
def delete(note_id):
    _owned_note_or_404(note_id)
    update("DELETE FROM generated_notes WHERE id = %s AND user_id = %s", (note_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True})
    flash("Notes deleted.", "success")
    return redirect(url_for("notes.index"))
