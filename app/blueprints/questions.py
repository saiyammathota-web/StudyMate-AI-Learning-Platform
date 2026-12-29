"""AI Question Generator blueprint (6 question formats, filters, downloads, quiz conversion)."""
import json
import uuid

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import Pagination, fetch_all, fetch_one, tx, update
from ..security import clean_str, login_required, normalize_enum, parse_int, record_activity, wants_json
from ..services.ai_service import AIUnavailableError, DIFFICULTIES, QUESTION_TYPES, get_ai_service
from ..services.analytics import log_study_time
from ..services.document_chunks import gather_context_chunks
from ..services.export_service import send_download

bp = Blueprint("questions", __name__, url_prefix="/questions")


def _extract_types(payload):
    raw = payload.get("question_types")
    if raw is None:
        raw = payload.get("question_type") or payload.get("types")
    types = []
    if isinstance(raw, str):
        candidates = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        candidates = []
        for item in raw:
            candidates.extend(str(item).split(","))
    else:
        candidates = []
    for t in candidates:
        t = t.strip().lower()
        if t in QUESTION_TYPES and t not in types:
            types.append(t)
    if not types and not request.is_json:
        form_multi = request.form.getlist("question_types")
        for t in form_multi:
            if t in QUESTION_TYPES and t not in types:
                types.append(t)
    return types or ["mcq"]


@bp.get("/")
@login_required
def index():
    batch_id = clean_str(request.args.get("batch_id"), 32)
    qtype = request.args.get("type") or request.args.get("question_type") or ""
    if qtype not in QUESTION_TYPES:
        qtype = ""
    difficulty = request.args.get("difficulty") or ""
    if difficulty not in DIFFICULTIES:
        difficulty = ""
    q = clean_str(request.args.get("q"), 120)
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["user_id = %s"]
    params = [g.user["id"]]
    if batch_id:
        where.append("batch_id = %s")
        params.append(batch_id)
    if qtype:
        where.append("question_type = %s")
        params.append(qtype)
    if difficulty:
        where.append("difficulty = %s")
        params.append(difficulty)
    if q:
        where.append("(LOCATE(%s, LOWER(question_text)) > 0 OR LOCATE(%s, LOWER(topic)) > 0)")
        params.extend([q.lower(), q.lower()])
    where_sql = " AND ".join(where)

    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM generated_questions WHERE {where_sql}", params)["c"] or 0)
    pagination = Pagination(page, current_app.config["ITEMS_PER_PAGE"] + 4, total)
    questions = fetch_all(
        f"SELECT * FROM generated_questions WHERE {where_sql} ORDER BY id ASC LIMIT %s OFFSET %s",
        [*params, pagination.per_page, pagination.offset],
    )
    parsed_questions = []
    for qrow in questions:
        opts = qrow["options"]
        if isinstance(opts, str):
            try:
                opts = json.loads(opts)
            except ValueError:
                opts = None
        parsed_questions.append({**qrow, "options": opts})

    batches = fetch_all(
        """SELECT batch_id, MIN(created_at) AS created_at, COUNT(*) AS question_count,
                  GROUP_CONCAT(DISTINCT topic SEPARATOR ', ') AS topics
           FROM generated_questions WHERE user_id = %s
           GROUP BY batch_id ORDER BY MIN(created_at) DESC, batch_id DESC LIMIT 20""",
        (g.user["id"],),
    )
    docs = fetch_all("SELECT id, title, subject FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC", (g.user["id"],))

    return render_template(
        "questions/index.html",
        questions=parsed_questions,
        batches=batches,
        documents=docs,
        batch_id=batch_id,
        selected_type=qtype,
        selected_difficulty=difficulty,
        q=q,
        pagination=pagination,
        question_types=QUESTION_TYPES,
    )


@bp.post("/generate")
@login_required
def generate():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}

    types = _extract_types(payload)
    count = parse_int(payload.get("count") or payload.get("num_questions"), 5, min_val=1, max_val=30)
    difficulty = normalize_enum(payload.get("difficulty"), DIFFICULTIES, "medium")
    topic = clean_str(payload.get("topic"), 220, None) or None
    doc_raw = payload.get("document_id", "all")

    chunks = gather_context_chunks(g.user["id"], document_id=doc_raw, topic=topic, max_chunks=36)
    if not chunks:
        msg = "No PDF content found for the selected scope. Please upload a PDF first."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("questions.index"))

    try:
        ai = get_ai_service()
        generated, model_used = ai.generate_questions(types, count, difficulty, chunks, topic=topic)
    except AIUnavailableError as exc:
        msg = f"Question generation failed: {exc}"
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 503
        flash(msg, "danger")
        return redirect(url_for("questions.index"))

    batch_id = uuid.uuid4().hex
    doc_id_for_q = None
    if str(doc_raw).isdigit() and int(doc_raw) > 0:
        doc_id_for_q = int(doc_raw)

    with tx() as cur:
        for q in generated:
            cur.execute(
                """INSERT INTO generated_questions
                   (user_id, document_id, batch_id, topic, question_type, difficulty, question_text, options, answer, explanation, marks, model_used)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    g.user["id"], doc_id_for_q, batch_id, topic, q["question_type"], difficulty,
                    q["question_text"], json.dumps(q["options"]) if q["options"] else None,
                    q["answer"], q.get("explanation"), int(q.get("marks", 1)), model_used,
                ),
            )

    record_activity("generate_questions", f"Generated {len(generated)} {difficulty} question(s)", user_id=g.user["id"])
    log_study_time(g.user["id"], 45, activity_type="notes", document_id=doc_id_for_q)

    target_url = url_for("questions.index", batch_id=batch_id)
    if wants_json():
        return jsonify({
            "ok": True, "batch_id": batch_id, "count": len(generated),
            "model_used": model_used, "redirect_url": target_url,
        }), 201

    flash(f"Generated {len(generated)} {difficulty} question(s) successfully!", "success")
    return redirect(target_url)


def _filtered_questions_for_export():
    batch_id = clean_str(request.args.get("batch_id"), 32)
    qtype = request.args.get("type") or request.args.get("question_type") or ""
    difficulty = request.args.get("difficulty") or ""
    ids_raw = request.args.get("ids", "")
    ids = [int(x) for x in ids_raw.split(",") if x.strip().isdigit()][:200]

    where = ["user_id = %s"]
    params = [g.user["id"]]
    if batch_id:
        where.append("batch_id = %s")
        params.append(batch_id)
    if qtype in QUESTION_TYPES:
        where.append("question_type = %s")
        params.append(qtype)
    if difficulty in DIFFICULTIES:
        where.append("difficulty = %s")
        params.append(difficulty)
    if ids:
        placeholders = ", ".join(["%s"] * len(ids))
        where.append(f"id IN ({placeholders})")
        params.extend(ids)

    rows = fetch_all(
        f"SELECT * FROM generated_questions WHERE {' AND '.join(where)} ORDER BY id ASC LIMIT 300",
        params,
    )
    for r in rows:
        if isinstance(r["options"], str):
            try:
                r["options"] = json.loads(r["options"])
            except ValueError:
                r["options"] = None
    return rows, (batch_id or qtype or "Practice Questions")


def _format_questions_markdown(rows, label):
    lines = [f"# Question Practice Sheet", "", f"*Filter / Batch: {label} • Total Questions: {len(rows)} • Generated by StudyMate*", ""]
    lines.append("## Part I — Questions")
    lines.append("")
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for i, r in enumerate(rows, 1):
        type_label = QUESTION_TYPES.get(r["question_type"], (r["question_type"],))[0]
        lines.append(f"### Q{i}. {r['question_text']}")
        lines.append(f"*Type: {type_label} | Difficulty: {r['difficulty'].title()} | Marks: {r['marks']}*")
        lines.append("")
        if r.get("options") and r["question_type"] == "mcq":
            for j, opt in enumerate(r["options"]):
                lines.append(f"{letters[j]}. {opt}")
            lines.append("")
        elif r.get("options"):
            lines.append("Options: " + " / ".join(r["options"]))
            lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Part II — Answer Key & Explanations")
    lines.append("")
    for i, r in enumerate(rows, 1):
        lines.append(f"**Q{i}. Answer:** {r['answer']}")
        if r.get("explanation"):
            lines.append(f"*Explanation:* {r['explanation']}")
        lines.append("")
    return "\n".join(lines)


@bp.get("/download/<fmt>")
@bp.get("/export/<fmt>")
@login_required
def download(fmt):
    if fmt not in ("pdf", "md", "txt"):
        abort(404)
    rows, label = _filtered_questions_for_export()
    if not rows:
        flash("There are no questions matching this filter to download yet.", "info")
        return redirect(url_for("questions.index"))
    content = _format_questions_markdown(rows, label)
    return send_download(f"studymate-questions-{label}", content, fmt=fmt, subtitle=f"Question Set ({len(rows)} questions) | StudyMate")


@bp.post("/convert-to-quiz")
@login_required
def convert_to_quiz():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}

    raw_ids = payload.get("question_ids")
    raw_values = []
    if hasattr(payload, "getlist"):
        # HTML forms submit multiple checkboxes as repeated keys: question_ids=1&question_ids=2
        raw_values.extend(payload.getlist("question_ids"))
    elif isinstance(raw_ids, list):
        raw_values.extend(raw_ids)
    elif raw_ids is not None:
        raw_values.append(raw_ids)
    if not raw_values:
        raw_values.extend(request.form.getlist("question_ids"))

    ids = []
    for v in raw_values:
        for part in str(v).split(","):
            part = part.strip()
            if part.isdigit():
                iid = int(part)
                if iid not in ids:
                    ids.append(iid)

    ids = ids[:50]
    if not ids:
        msg = "Please select at least one MCQ question to convert into a quiz."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("questions.index"))

    placeholders = ", ".join(["%s"] * len(ids))
    rows = fetch_all(
        f"SELECT * FROM generated_questions WHERE id IN ({placeholders}) AND user_id = %s AND question_type = 'mcq'",
        [*ids, g.user["id"]],
    )
    valid_mcqs = []
    for r in rows:
        opts = r["options"]
        if isinstance(opts, str):
            try:
                opts = json.loads(opts)
            except ValueError:
                continue
        if not isinstance(opts, list) or len(opts) < 4:
            continue
        opts = opts[:4]
        ans = (r["answer"] or "").strip().lower()
        ci = next((i for i, o in enumerate(opts) if str(o).strip().lower() == ans), None)
        if ci is None:
            continue
        valid_mcqs.append((r, opts, ci))

    if not valid_mcqs:
        msg = "None of the selected questions could be converted (only MCQs with 4 options and matching answer are supported)."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("questions.index"))

    title = clean_str(payload.get("title"), 200) or f"Practice Quiz from Questions ({len(valid_mcqs)} MCQs)"
    duration = parse_int(payload.get("duration_minutes"), max(2, len(valid_mcqs) * 2), min_val=1, max_val=120)

    with tx() as cur:
        cur.execute(
            """INSERT INTO quizzes (user_id, title, topic, difficulty, total_questions, duration_minutes, pass_percentage, source)
               VALUES (%s, %s, %s, %s, %s, %s, 60, 'manual')""",
            (g.user["id"], title, "Generated Questions", valid_mcqs[0][0]["difficulty"], len(valid_mcqs), duration),
        )
        quiz_id = cur.lastrowid
        for order, (r, opts, ci) in enumerate(valid_mcqs, 1):
            cur.execute(
                "INSERT INTO quiz_questions (quiz_id, question_order, question_text, options, correct_index, explanation, marks) VALUES (%s,%s,%s,%s,%s,%s,1)",
                (quiz_id, order, r["question_text"], json.dumps(opts), ci, r["explanation"]),
            )

    record_activity("generate_quiz", f"Created quiz '{title}' from generated questions", user_id=g.user["id"])
    target = url_for("quizzes.detail", quiz_id=quiz_id)
    if wants_json():
        return jsonify({"ok": True, "quiz_id": quiz_id, "redirect_url": target}), 201
    flash(f"Quiz '{title}' created from {len(valid_mcqs)} MCQs!", "success")
    return redirect(target)


@bp.post("/<int:question_id>/delete")
@login_required
def delete(question_id):
    existing = fetch_one("SELECT id, batch_id FROM generated_questions WHERE id = %s AND user_id = %s", (question_id, g.user["id"]))
    if not existing:
        abort(404)
    update("DELETE FROM generated_questions WHERE id = %s AND user_id = %s", (question_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True})
    flash("Question removed.", "success")
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else url_for("questions.index"))
