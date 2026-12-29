"""Public pages (landing, about, health check, avatar serving)."""
from flask import Blueprint, abort, jsonify, render_template, send_file

from ..db import fetch_all, fetch_one
from ..services.pdf_service import avatar_absolute_path

bp = Blueprint("main", __name__)


@bp.get("/")
def landing():
    announcements = fetch_all(
        "SELECT id, title, body, published_at FROM announcements WHERE is_published = 1 AND audience = 'all' ORDER BY published_at DESC LIMIT 3"
    )
    stats_row = fetch_one(
        """SELECT
            (SELECT COUNT(*) FROM documents) AS pdfs,
            (SELECT COUNT(*) FROM chat_messages WHERE role = 'user') AS questions,
            (SELECT COUNT(*) FROM quiz_attempts WHERE status IN ('submitted','auto_submitted')) AS quizzes,
            (SELECT COUNT(*) FROM users WHERE role = 'student' AND is_active = 1) AS students"""
    )
    return render_template("landing.html", announcements=announcements, platform_stats=stats_row)


@bp.get("/about")
def about():
    return render_template("about.html")


@bp.get("/health")
def health():
    try:
        fetch_one("SELECT 1 AS ok")
        return jsonify({"status": "ok", "app": "StudyMate", "database": "connected"}), 200
    except Exception:
        return jsonify({"status": "degraded", "app": "StudyMate", "database": "unreachable"}), 503


@bp.get("/avatars/<path:filename>")
def serve_avatar(filename):
    path = avatar_absolute_path(filename)
    if not path or not path.is_file():
        abort(404)
    return send_file(path, max_age=3600)
