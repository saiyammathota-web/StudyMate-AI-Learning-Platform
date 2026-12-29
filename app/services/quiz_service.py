"""Quiz retrieval, answer-safe serialization, and server-side grading."""
import json
from datetime import datetime

from ..db import fetch_all, fetch_one, tx


def _parse_json_field(value, default):
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def get_owned_quiz(quiz_id, user_id, allow_admin=False):
    if allow_admin:
        return fetch_one("SELECT * FROM quizzes WHERE id = %s", (quiz_id,))
    return fetch_one("SELECT * FROM quizzes WHERE id = %s AND user_id = %s", (quiz_id, user_id))


def get_quiz_questions(quiz_id, include_answers=False):
    rows = fetch_all(
        "SELECT * FROM quiz_questions WHERE quiz_id = %s ORDER BY question_order ASC, id ASC",
        (quiz_id,),
    )
    out = []
    for r in rows:
        item = {
            "id": r["id"],
            "question_order": r["question_order"],
            "question_text": r["question_text"],
            "options": _parse_json_field(r["options"], []),
            "marks": int(r["marks"]),
        }
        if include_answers:
            item["correct_index"] = int(r["correct_index"])
            item["explanation"] = r["explanation"] or ""
        out.append(item)
    return out


def serialize_for_taking(questions):
    """Return ONLY fields safe for the quiz-taking page — never correct answers."""
    return [
        {
            "id": q["id"],
            "number": q["question_order"],
            "question_text": q["question_text"],
            "options": q["options"],
            "marks": q["marks"],
        }
        for q in questions
    ]


def parse_attempt_answers(answers_json):
    data = _parse_json_field(answers_json, {})
    if not isinstance(data, dict):
        return {}
    return data


def grade_and_save_attempt(attempt, quiz, raw_answers, now=None, forced_status=None):
    """Grade an attempt atomically and idempotently.

    Only attempts still in status 'in_progress' can be graded; re-submission returns
    the already-stored score without mutating results.
    """
    now = now or datetime.now()
    if attempt["status"] != "in_progress":
        return build_review_payload(attempt, quiz, get_quiz_questions(quiz["id"], include_answers=True))

    questions = get_quiz_questions(quiz["id"], include_answers=True)
    started_at = attempt["started_at"]
    elapsed = max(0, int((now - started_at).total_seconds())) if isinstance(started_at, datetime) else 0
    time_limit_seconds = int(quiz["duration_minutes"]) * 60
    expired = elapsed > time_limit_seconds + 30  # 30s network grace

    status = forced_status or ("auto_submitted" if expired else "submitted")

    clean_answers = {}
    score = 0.0
    max_score = 0.0
    correct_count = 0

    for q in questions:
        qid = str(q["id"])
        chosen_raw = raw_answers.get(qid, raw_answers.get(q["id"]))
        chosen = None
        if chosen_raw is not None and chosen_raw != "":
            try:
                ci = int(chosen_raw)
                if 0 <= ci < len(q["options"]):
                    chosen = ci
            except (TypeError, ValueError):
                chosen = None

        if chosen is not None:
            clean_answers[qid] = chosen
        is_correct = chosen is not None and chosen == int(q["correct_index"])
        marks = int(q.get("marks", 1))
        max_score += marks
        if is_correct:
            score += marks
            correct_count += 1

    total_questions = len(questions)
    percentage = round((score / max_score * 100.0), 2) if max_score > 0 else 0.0
    passed = 1 if percentage >= float(quiz["pass_percentage"]) else 0

    with tx() as cur:
        cur.execute(
            """UPDATE quiz_attempts
               SET status = %s, answers = %s, correct_count = %s, total_questions = %s,
                   score = %s, max_score = %s, percentage = %s, passed = %s,
                   time_taken_seconds = %s, submitted_at = %s
               WHERE id = %s AND status = 'in_progress'""",
            (
                status, json.dumps(clean_answers), correct_count, total_questions,
                round(score, 2), round(max_score, 2), percentage, passed,
                elapsed, now, attempt["id"],
            ),
        )
        updated = cur.rowcount

    if updated == 0:
        # Someone else submitted first — fetch stored result
        fresh = fetch_one("SELECT * FROM quiz_attempts WHERE id = %s", (attempt["id"],))
        return build_review_payload(fresh, quiz, questions)

    updated_attempt = fetch_one("SELECT * FROM quiz_attempts WHERE id = %s", (attempt["id"],))
    return build_review_payload(updated_attempt, quiz, questions)


def build_review_payload(attempt, quiz, questions_with_answers):
    stored = parse_attempt_answers(attempt["answers"])
    review = []
    for q in questions_with_answers:
        qid = str(q["id"])
        chosen = stored.get(qid)
        chosen = int(chosen) if chosen is not None else None
        is_correct = chosen is not None and chosen == int(q["correct_index"])
        review.append({
            "id": q["id"],
            "question_order": q["question_order"],
            "question_text": q["question_text"],
            "options": q["options"],
            "chosen_index": chosen,
            "correct_index": int(q["correct_index"]),
            "is_correct": is_correct,
            "explanation": q.get("explanation") or "",
            "marks": int(q.get("marks", 1)),
        })
    return {
        "attempt_id": attempt["id"],
        "status": attempt["status"],
        "score": float(attempt["score"]),
        "max_score": float(attempt["max_score"]),
        "correct_count": int(attempt["correct_count"]),
        "total_questions": int(attempt["total_questions"]),
        "percentage": float(attempt["percentage"]),
        "passed": bool(attempt["passed"]),
        "pass_percentage": int(quiz["pass_percentage"]),
        "time_taken_seconds": int(attempt["time_taken_seconds"] or 0),
        "submitted_at": attempt["submitted_at"],
        "started_at": attempt["started_at"],
        "review": review,
    }
