"""AI Quiz System blueprint: generation, timed attempts, grading, explanations, history."""
import json
from datetime import datetime

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import fetch_all, fetch_one, insert, tx, update
from ..security import (
    add_notification, clean_str, login_required, normalize_enum, parse_int,
    record_activity, wants_json,
)
from ..services.ai_service import AIUnavailableError, DIFFICULTIES, get_ai_service
from ..services.analytics import get_user_settings, log_study_time
from ..services.document_chunks import gather_context_chunks
from ..services.quiz_service import (
    build_review_payload, get_owned_quiz, get_quiz_questions, grade_and_save_attempt,
    serialize_for_taking,
)

bp = Blueprint("quizzes", __name__, url_prefix="/quizzes")


def _extract_answers_from_request(questions):
    """Accept JSON {'answers': {...}} or form fields q_<id>, question_<id>, answers[<id>]."""
    if request.is_json:
        data = request.get_json(silent=True) or {}
        answers = data.get("answers", data)
        if isinstance(answers, dict):
            return {str(k): v for k, v in answers.items()}
        return {}

    answers = {}
    for q in questions:
        qid = q["id"]
        val = (
            request.form.get(f"q_{qid}")
            or request.form.get(f"question_{qid}")
            or request.form.get(f"answers[{qid}]")
            or request.form.get(str(qid))
        )
        if val is not None and val != "":
            answers[str(qid)] = val
    return answers


def _submit_and_record(attempt, quiz):
    was_in_progress = attempt["status"] == "in_progress"
    questions_full = get_quiz_questions(quiz["id"], include_answers=True)
    raw_answers = _extract_answers_from_request(questions_full) if was_in_progress else {}
    payload = grade_and_save_attempt(attempt, quiz, raw_answers)

    if was_in_progress:
        title = quiz["title"]
        record_activity(
            "quiz_completed",
            f"Completed quiz '{clean_str(title, 80)}' — {payload['percentage']:.0f}% ({payload['correct_count']}/{payload['total_questions']})",
            user_id=g.user["id"],
        )
        add_notification(
            g.user["id"],
            f"Quiz completed: {clean_str(title, 120)}",
            f"You scored {payload['score']:.0f}/{payload['max_score']:.0f} ({payload['percentage']:.1f}%). "
            + ("Congratulations — you passed!" if payload["passed"] else "Review the explanations to strengthen weak areas."),
            ntype="quiz",
            link_url=url_for("quizzes.result", attempt_id=attempt["id"]),
        )
        log_study_time(g.user["id"], payload["time_taken_seconds"] or 60, activity_type="quiz", document_id=quiz["document_id"])
    return payload


@bp.get("/")
@login_required
def index():
    difficulty = request.args.get("difficulty", "")
    if difficulty not in DIFFICULTIES:
        difficulty = ""
    q = clean_str(request.args.get("q"), 120)

    where = ["q.user_id = %s"]
    params = [g.user["id"]]
    if difficulty:
        where.append("q.difficulty = %s")
        params.append(difficulty)
    if q:
        where.append("(LOCATE(%s, LOWER(q.title)) > 0 OR LOCATE(%s, LOWER(q.topic)) > 0)")
        params.extend([q.lower(), q.lower()])

    quizzes = fetch_all(
        f"""SELECT q.*,
              (SELECT COUNT(*) FROM quiz_attempts a WHERE a.quiz_id = q.id AND a.status IN ('submitted','auto_submitted')) AS attempts_count,
              (SELECT MAX(a.percentage) FROM quiz_attempts a WHERE a.quiz_id = q.id AND a.status IN ('submitted','auto_submitted')) AS best_pct,
              (SELECT a.id FROM quiz_attempts a WHERE a.quiz_id = q.id AND a.user_id = q.user_id AND a.status = 'in_progress' ORDER BY a.id DESC LIMIT 1) AS active_attempt_id
            FROM quizzes q WHERE {' AND '.join(where)} ORDER BY q.created_at DESC, q.id DESC LIMIT 60""",
        params,
    )

    attempts = fetch_all(
        """SELECT a.*, q.title AS quiz_title, q.difficulty, q.subject, q.pass_percentage
           FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s ORDER BY a.id DESC LIMIT 30""",
        (g.user["id"],),
    )
    summary = fetch_one(
        """SELECT COUNT(*) AS completed, COALESCE(AVG(percentage),0) AS avg_pct,
                  COALESCE(MAX(percentage),0) AS best_pct,
                  SUM(CASE WHEN passed = 1 THEN 1 ELSE 0 END) AS passed_count
           FROM quiz_attempts WHERE user_id = %s AND status IN ('submitted','auto_submitted')""",
        (g.user["id"],),
    )
    docs = fetch_all("SELECT id, title, subject FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC", (g.user["id"],))
    settings = get_user_settings(g.user["id"])

    return render_template(
        "quizzes/index.html",
        quizzes=quizzes,
        attempts=attempts,
        summary=summary,
        documents=docs,
        settings=settings,
        difficulty=difficulty,
        q=q,
    )


@bp.post("/generate")
@login_required
def generate():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    settings = get_user_settings(g.user["id"])

    num_q = parse_int(payload.get("num_questions") or payload.get("count"), settings["default_quiz_questions"] if settings else 5, min_val=1, max_val=25)
    difficulty = normalize_enum(payload.get("difficulty"), DIFFICULTIES, "medium")
    duration = parse_int(payload.get("duration_minutes"), max(2, num_q * 2), min_val=1, max_val=120)
    pass_pct = parse_int(payload.get("pass_percentage"), 60, min_val=10, max_val=100)
    topic = clean_str(payload.get("topic"), 200, None) or None
    subject = clean_str(payload.get("subject"), 120, None) or None
    custom_title = clean_str(payload.get("title"), 200, None) or None
    doc_raw = payload.get("document_id", "all")

    chunks = gather_context_chunks(g.user["id"], document_id=doc_raw, topic=topic, max_chunks=36)
    if not chunks:
        msg = "No PDF study material found for this scope. Please upload a PDF first."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("quizzes.index"))

    try:
        ai = get_ai_service()
        title, mcqs, model_used = ai.generate_quiz(num_q, difficulty, chunks, topic=topic)
    except AIUnavailableError as exc:
        msg = f"Quiz generation failed: {exc}"
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 503
        flash(msg, "danger")
        return redirect(url_for("quizzes.index"))

    final_title = custom_title or title
    doc_id_for_q = int(doc_raw) if str(doc_raw).isdigit() and int(doc_raw) > 0 else None

    with tx() as cur:
        cur.execute(
            """INSERT INTO quizzes (user_id, document_id, title, subject, topic, difficulty, total_questions, duration_minutes, pass_percentage, source)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ai')""",
            (g.user["id"], doc_id_for_q, final_title[:200], subject or (chunks[0].get("document_subject") or None), topic, difficulty, len(mcqs), duration, pass_pct),
        )
        quiz_id = cur.lastrowid
        for order, q in enumerate(mcqs, 1):
            cur.execute(
                "INSERT INTO quiz_questions (quiz_id, question_order, question_text, options, correct_index, explanation, marks) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (quiz_id, order, q["question_text"], json.dumps(q["options"]), int(q["correct_index"]), q.get("explanation"), int(q.get("marks", 1))),
            )

    record_activity("generate_quiz", f"Generated {difficulty} quiz '{clean_str(final_title, 80)}' ({len(mcqs)} questions)", user_id=g.user["id"])
    target = url_for("quizzes.detail", quiz_id=quiz_id)
    if wants_json():
        return jsonify({"ok": True, "quiz_id": quiz_id, "redirect_url": target, "model_used": model_used}), 201
    flash(f"Quiz '{final_title}' with {len(mcqs)} MCQs is ready!", "success")
    return redirect(target)


@bp.get("/<int:quiz_id>")
@login_required
def detail(quiz_id):
    quiz = get_owned_quiz(quiz_id, g.user["id"])
    if not quiz:
        abort(404)
    questions = get_quiz_questions(quiz_id, include_answers=True)
    attempts = fetch_all(
        "SELECT * FROM quiz_attempts WHERE quiz_id = %s AND user_id = %s ORDER BY id DESC LIMIT 20",
        (quiz_id, g.user["id"]),
    )
    active_attempt = next((a for a in attempts if a["status"] == "in_progress"), None)
    return render_template("quizzes/detail.html", quiz=quiz, questions=questions, attempts=attempts, active_attempt=active_attempt)


@bp.post("/<int:quiz_id>/start")
@login_required
def start(quiz_id):
    quiz = get_owned_quiz(quiz_id, g.user["id"])
    if not quiz:
        abort(404)

    now = datetime.now()
    duration_secs = int(quiz["duration_minutes"]) * 60

    with tx() as cur:
        cur.execute(
            "SELECT * FROM quiz_attempts WHERE quiz_id = %s AND user_id = %s AND status = 'in_progress' ORDER BY id DESC LIMIT 1 FOR UPDATE",
            (quiz_id, g.user["id"]),
        )
        existing = cur.fetchone()
        if existing:
            elapsed = int((now - existing["started_at"]).total_seconds())
            if elapsed <= duration_secs + 5:
                target_id = existing["id"]
                resume = True
            else:
                # Close expired attempt via auto-grading outside lock after commit; create fresh below
                target_id = None
                resume = False
        else:
            target_id = None
            resume = False

    if resume and target_id:
        if wants_json():
            return jsonify({"ok": True, "attempt_id": target_id, "redirect_url": url_for("quizzes.take", attempt_id=target_id)})
        return redirect(url_for("quizzes.take", attempt_id=target_id))

    # Grade any stale expired in_progress attempts so they don't linger
    stale = fetch_all(
        "SELECT * FROM quiz_attempts WHERE quiz_id = %s AND user_id = %s AND status = 'in_progress'",
        (quiz_id, g.user["id"]),
    )
    for st in stale:
        grade_and_save_attempt(st, quiz, {}, now=now, forced_status="auto_submitted")

    attempt_id = insert(
        "INSERT INTO quiz_attempts (quiz_id, user_id, status, started_at, total_questions) VALUES (%s, %s, 'in_progress', %s, %s)",
        (quiz_id, g.user["id"], now, int(quiz["total_questions"])),
    )
    target_url = url_for("quizzes.take", attempt_id=attempt_id)
    if wants_json():
        return jsonify({"ok": True, "attempt_id": attempt_id, "redirect_url": target_url}), 201
    return redirect(target_url)


def _load_owned_attempt_or_404(attempt_id):
    attempt = fetch_one("SELECT * FROM quiz_attempts WHERE id = %s AND user_id = %s", (attempt_id, g.user["id"]))
    if not attempt:
        abort(404)
    return attempt


@bp.get("/attempt/<int:attempt_id>/take")
@login_required
def take(attempt_id):
    attempt = _load_owned_attempt_or_404(attempt_id)
    quiz = get_owned_quiz(attempt["quiz_id"], g.user["id"])
    if not quiz:
        abort(404)

    if attempt["status"] != "in_progress":
        return redirect(url_for("quizzes.result", attempt_id=attempt_id))

    now = datetime.now()
    duration_secs = int(quiz["duration_minutes"]) * 60
    elapsed = max(0, int((now - attempt["started_at"]).total_seconds()))
    remaining = duration_secs - elapsed
    if remaining <= 0:
        _submit_and_record(attempt, quiz)
        flash("Time was up, so your quiz was submitted automatically.", "info")
        return redirect(url_for("quizzes.result", attempt_id=attempt_id))

    # CRITICAL: never include correct_index or explanation in questions sent to browser
    questions_safe = serialize_for_taking(get_quiz_questions(quiz["id"], include_answers=False))
    quiz_config = {
        "attempt_id": attempt["id"],
        "quiz_id": quiz["id"],
        "duration_seconds": duration_secs,
        "remaining_seconds": max(1, remaining),
        "total_questions": len(questions_safe),
        "submit_url": url_for("quizzes.submit", attempt_id=attempt_id),
        "result_url": url_for("quizzes.result", attempt_id=attempt_id),
    }
    return render_template("quizzes/take.html", quiz=quiz, attempt=attempt, questions=questions_safe, quiz_config=quiz_config)


@bp.post("/attempt/<int:attempt_id>/submit")
@login_required
def submit(attempt_id):
    attempt = _load_owned_attempt_or_404(attempt_id)
    quiz = get_owned_quiz(attempt["quiz_id"], g.user["id"])
    if not quiz:
        abort(404)

    payload = _submit_and_record(attempt, quiz)
    target = url_for("quizzes.result", attempt_id=attempt_id)
    if wants_json():
        return jsonify({
            "ok": True, "redirect_url": target, "percentage": payload["percentage"],
            "score": payload["score"], "max_score": payload["max_score"], "passed": payload["passed"],
        })
    return redirect(target)


@bp.get("/attempt/<int:attempt_id>/result")
@login_required
def result(attempt_id):
    attempt = _load_owned_attempt_or_404(attempt_id)
    quiz = get_owned_quiz(attempt["quiz_id"], g.user["id"])
    if not quiz:
        abort(404)

    if attempt["status"] == "in_progress":
        duration_secs = int(quiz["duration_minutes"]) * 60
        elapsed = int((datetime.now() - attempt["started_at"]).total_seconds())
        if elapsed <= duration_secs:
            return redirect(url_for("quizzes.take", attempt_id=attempt_id))
        _submit_and_record(attempt, quiz)
        attempt = fetch_one("SELECT * FROM quiz_attempts WHERE id = %s", (attempt_id,))

    questions_full = get_quiz_questions(quiz["id"], include_answers=True)
    review_data = build_review_payload(attempt, quiz, questions_full)
    quiz_attempts = fetch_all(
        "SELECT id, percentage, submitted_at FROM quiz_attempts WHERE quiz_id = %s AND user_id = %s AND status IN ('submitted','auto_submitted') ORDER BY id ASC LIMIT 20",
        (quiz["id"], g.user["id"]),
    )
    return render_template("quizzes/result.html", quiz=quiz, attempt=attempt, data=review_data, quiz_attempts=quiz_attempts)


@bp.post("/<int:quiz_id>/delete")
@login_required
def delete(quiz_id):
    quiz = get_owned_quiz(quiz_id, g.user["id"])
    if not quiz:
        abort(404)
    update("DELETE FROM quizzes WHERE id = %s AND user_id = %s", (quiz_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True})
    flash("Quiz and its attempt history deleted.", "success")
    return redirect(url_for("quizzes.index"))
