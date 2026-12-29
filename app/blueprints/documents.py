"""PDF document management: upload, extract, list/search/filter, preview, download, edit, delete."""
import json

from flask import (
    Blueprint, abort, current_app, flash, g, jsonify, redirect,
    render_template, request, send_file, url_for,
)

from ..db import Pagination, fetch_all, fetch_one, insert, tx, update
from ..security import clean_str, login_required, parse_int, record_activity, wants_json
from ..services.pdf_service import (
    PDFProcessingError, clean_display_title, document_absolute_path,
    extract_pdf_data, remove_stored_file, store_document_pdf, validate_uploaded_pdf,
)

bp = Blueprint("documents", __name__, url_prefix="/documents")


@bp.get("/")
@login_required
def index():
    q = clean_str(request.args.get("q"), 120)
    subject = clean_str(request.args.get("subject"), 120)
    sort = request.args.get("sort", "newest")
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["user_id = %s"]
    params = [g.user["id"]]
    if q:
        like_term = q.lower()
        where.append("(LOCATE(%s, LOWER(title)) > 0 OR LOCATE(%s, LOWER(original_filename)) > 0 OR LOCATE(%s, LOWER(description)) > 0)")
        params.extend([like_term, like_term, like_term])
    if subject:
        where.append("subject = %s")
        params.append(subject)

    where_sql = " AND ".join(where)
    sort_map = {
        "newest": "uploaded_at DESC, id DESC",
        "oldest": "uploaded_at ASC, id ASC",
        "title": "title ASC",
        "pages": "page_count DESC",
        "size": "file_size DESC",
    }
    order_sql = sort_map.get(sort, "uploaded_at DESC, id DESC")

    count_row = fetch_one(f"SELECT COUNT(*) AS c FROM documents WHERE {where_sql}", params)
    total = int(count_row["c"] or 0)
    pagination = Pagination(page, current_app.config["ITEMS_PER_PAGE"], total)

    docs = fetch_all(
        f"SELECT * FROM documents WHERE {where_sql} ORDER BY {order_sql} LIMIT %s OFFSET %s",
        [*params, pagination.per_page, pagination.offset],
    )
    subjects_rows = fetch_all("SELECT DISTINCT subject FROM documents WHERE user_id = %s ORDER BY subject", (g.user["id"],))
    subjects = [r["subject"] for r in subjects_rows]
    agg = fetch_one(
        "SELECT COUNT(*) AS c, COALESCE(SUM(file_size),0) AS bytes, COALESCE(SUM(page_count),0) AS pages FROM documents WHERE user_id = %s",
        (g.user["id"],),
    )

    return render_template(
        "documents/index.html",
        documents=docs,
        subjects=subjects,
        pagination=pagination,
        q=q,
        selected_subject=subject,
        sort=sort,
        agg=agg,
    )


@bp.post("/upload")
@login_required
def upload():
    files = request.files.getlist("files") or []
    single_fallback = request.files.get("file") or request.files.get("pdf_file")
    if single_fallback and single_fallback.filename and single_fallback not in files:
        files.append(single_fallback)
    files = [f for f in files if f and f.filename]

    if not files:
        msg = "Please choose at least one PDF file to upload."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("documents.index"))

    if len(files) > 10:
        msg = "You can upload at most 10 PDFs at once."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("documents.index"))

    default_subject = clean_str(request.form.get("subject"), 120) or "General"
    custom_title = clean_str(request.form.get("title"), 200)
    description = clean_str(request.form.get("description"), 1000, None) or None

    uploaded_docs = []
    errors = []

    for f in files:
        pdf_bytes, err = validate_uploaded_pdf(f)
        if err:
            errors.append(f"{f.filename}: {err}")
            continue

        try:
            data = extract_pdf_data(pdf_bytes)
        except PDFProcessingError as exc:
            errors.append(f"{f.filename}: {exc}")
            continue

        rel_path, stored_name, file_size = store_document_pdf(pdf_bytes)
        title = custom_title if (custom_title and len(files) == 1) else clean_display_title(None, f.filename)
        from werkzeug.utils import secure_filename

        orig_name = secure_filename(f.filename) or f"{title}.pdf"

        try:
            with tx() as cur:
                cur.execute(
                    """INSERT INTO documents
                       (user_id, title, original_filename, stored_filename, file_path, file_size, page_count, word_count, subject, description, extracted_text, processing_status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ready')""",
                    (
                        g.user["id"], title, orig_name, stored_name, rel_path, file_size,
                        data["page_count"], data["word_count"], default_subject, description, data["full_text"],
                    ),
                )
                doc_id = cur.lastrowid
                for ch in data["chunks"]:
                    cur.execute(
                        """INSERT INTO document_chunks (document_id, chunk_index, page_number, content, char_count)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (doc_id, ch["chunk_index"], ch["page_number"], ch["content"], ch["char_count"]),
                    )
        except Exception as exc:
            remove_stored_file(rel_path)
            current_app.logger.exception("Failed to save uploaded PDF metadata: %s", exc)
            errors.append(f"{f.filename}: Database storage failed.")
            continue

        uploaded_docs.append({
            "id": doc_id,
            "title": title,
            "subject": default_subject,
            "page_count": data["page_count"],
            "word_count": data["word_count"],
            "chunks": len(data["chunks"]),
        })
        record_activity("upload_pdf", f"Uploaded PDF '{title}' ({data['page_count']} pages)", user_id=g.user["id"])

    if uploaded_docs:
        # First upload celebration notification
        cnt_row = fetch_one("SELECT COUNT(*) AS c FROM documents WHERE user_id = %s", (g.user["id"],))
        if cnt_row and int(cnt_row["c"]) == len(uploaded_docs) and len(uploaded_docs) == 1:
            insert(
                "INSERT INTO notifications (user_id, title, message, type, link_url) VALUES (%s, %s, %s, 'success', %s)",
                (
                    g.user["id"],
                    "First PDF uploaded successfully!",
                    f"'{uploaded_docs[0]['title']}' is ready. Open the AI PDF Chatbot to ask questions or generate notes.",
                    f"/chat?document_id={uploaded_docs[0]['id']}",
                ),
            )

    if wants_json():
        status_code = 201 if uploaded_docs and not errors else (200 if uploaded_docs else 400)
        return jsonify({
            "ok": bool(uploaded_docs),
            "uploaded": uploaded_docs,
            "errors": errors,
            "message": f"Uploaded {len(uploaded_docs)} PDF(s) successfully." + (f" {len(errors)} failed." if errors else ""),
        }), status_code

    if uploaded_docs:
        names = ", ".join(d["title"] for d in uploaded_docs[:3])
        flash(f"Uploaded {len(uploaded_docs)} PDF(s) successfully ({names}). Text & chunks extracted!", "success")
    for err in errors:
        flash(err, "danger")
    return redirect(url_for("documents.index"))


def _get_owned_or_404(doc_id):
    doc = fetch_one("SELECT * FROM documents WHERE id = %s AND user_id = %s", (doc_id, g.user["id"]))
    if not doc:
        abort(404)
    return doc


@bp.get("/<int:doc_id>")
@login_required
def detail(doc_id):
    doc = _get_owned_or_404(doc_id)
    chunk_count = fetch_one("SELECT COUNT(*) AS c FROM document_chunks WHERE document_id = %s", (doc_id,))
    related_chats = fetch_all(
        """SELECT cs.id, cs.title, cs.updated_at, COUNT(cm.id) AS message_count
           FROM chat_sessions cs LEFT JOIN chat_messages cm ON cm.session_id = cs.id
           WHERE cs.document_id = %s AND cs.user_id = %s
           GROUP BY cs.id ORDER BY cs.updated_at DESC LIMIT 5""",
        (doc_id, g.user["id"]),
    )
    related_notes = fetch_all(
        "SELECT id, title, notes_type, created_at FROM generated_notes WHERE document_id = %s AND user_id = %s ORDER BY created_at DESC LIMIT 5",
        (doc_id, g.user["id"]),
    )
    return render_template(
        "documents/detail.html",
        doc=doc,
        chunk_count=chunk_count["c"] if chunk_count else 0,
        related_chats=related_chats,
        related_notes=related_notes,
    )


@bp.get("/<int:doc_id>/preview")
@login_required
def preview(doc_id):
    doc = _get_owned_or_404(doc_id)
    page = parse_int(request.args.get("page"), 1, min_val=1, max_val=max(1, int(doc["page_count"] or 1)))
    return render_template("documents/preview.html", doc=doc, initial_page=page)


@bp.get("/<int:doc_id>/file")
@login_required
def file(doc_id):
    doc = _get_owned_or_404(doc_id)
    path = document_absolute_path(doc["file_path"])
    if not path.is_file():
        abort(404)
    update("UPDATE documents SET last_accessed_at = NOW() WHERE id = %s", (doc_id,))
    return send_file(path, mimetype="application/pdf", as_attachment=False, download_name=doc["original_filename"], conditional=True)


@bp.get("/<int:doc_id>/download")
@login_required
def download(doc_id):
    doc = _get_owned_or_404(doc_id)
    path = document_absolute_path(doc["file_path"])
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype="application/pdf", as_attachment=True, download_name=doc["original_filename"])


@bp.post("/<int:doc_id>/update")
@login_required
def update_doc(doc_id):
    doc = _get_owned_or_404(doc_id)
    title = clean_str(request.form.get("title"), 200) or doc["title"]
    subject = clean_str(request.form.get("subject"), 120) or doc["subject"]
    description = clean_str(request.form.get("description"), 1000, None) or None

    update(
        "UPDATE documents SET title = %s, subject = %s, description = %s WHERE id = %s AND user_id = %s",
        (title, subject, description, doc_id, g.user["id"]),
    )
    flash("Document details updated.", "success")
    return redirect(request.form.get("next_url") if request.form.get("next_url", "").startswith("/documents") else url_for("documents.detail", doc_id=doc_id))


@bp.post("/<int:doc_id>/delete")
@login_required
def delete(doc_id):
    doc = _get_owned_or_404(doc_id)
    rel_path = doc["file_path"]
    update("DELETE FROM documents WHERE id = %s AND user_id = %s", (doc_id, g.user["id"]))
    remove_stored_file(rel_path)
    record_activity("delete_pdf", f"Deleted PDF '{doc['title']}'", user_id=g.user["id"])
    if wants_json():
        return jsonify({"ok": True, "message": "Document deleted."})
    flash(f"'{doc['title']}' and its extracted text chunks were deleted.", "success")
    return redirect(url_for("documents.index"))
