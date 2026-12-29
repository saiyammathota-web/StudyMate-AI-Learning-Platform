"""StudyMate Flask application factory."""
import click
from datetime import date, datetime
from pathlib import Path

from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.security import generate_password_hash

from config import BASE_DIR, get_config

from .db import close_db, fetch_all, fetch_one, insert, tx
from .extensions import csrf


def create_app(config_object=None):
    app = Flask(__name__)
    app.url_map.strict_slashes = False
    if isinstance(config_object, type):
        cfg_class = config_object
    elif isinstance(config_object, str):
        cfg_class = get_config(config_object)
    else:
        cfg_class = get_config()
    app.config.from_object(cfg_class)
    if isinstance(config_object, dict):
        app.config.update(config_object)

    if (
        not app.config.get("TESTING")
        and not app.config.get("DEBUG")
        and app.config.get("SECRET_KEY") == "dev-only-change-me-studymate-secret-key"
    ):
        raise RuntimeError(
            "Insecure SECRET_KEY: set a strong random SECRET_KEY in .env before running in production."
        )

    # Ensure upload directories exist (outside static for privacy)
    upload_root = Path(app.config["UPLOAD_ROOT"])
    (upload_root / "documents").mkdir(parents=True, exist_ok=True)
    (upload_root / "avatars").mkdir(parents=True, exist_ok=True)

    csrf.init_app(app)
    app.teardown_appcontext(close_db)

    # ---------------- Request lifecycle ----------------
    @app.before_request
    def load_logged_in_user():
        g.user = None
        user_id = session.get("user_id")
        if user_id is None:
            return

        try:
            user = fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
        except Exception:
            # Database temporarily unreachable: fail safe (treat as logged out)
            session.clear()
            return

        if (
            not user
            or not user["is_active"]
            or session.get("session_version") != user["session_version"]
        ):
            reason = "inactive" if user and not user["is_active"] else "version"
            session.clear()
            if reason == "inactive":
                flash("Your account has been suspended or your session was terminated. Please contact support.", "warning")
            return

        g.user = user

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # SAMEORIGIN allows our own PDF preview <iframe> while blocking clickjacking from other sites
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.context_processor
    def inject_globals():
        from .services.analytics import get_user_settings

        unread_count = 0
        top_notifications = []
        settings = None
        if getattr(g, "user", None):
            settings = get_user_settings(g.user["id"])
            if not hasattr(g, "_unread_cached"):
                row = fetch_one("SELECT COUNT(*) AS c FROM notifications WHERE user_id = %s AND is_read = 0", (g.user["id"],))
                g._unread_count = int(row["c"] or 0) if row else 0
                g._top_notifications = fetch_all(
                    "SELECT id, title, message, type, link_url, is_read, created_at FROM notifications WHERE user_id = %s ORDER BY id DESC LIMIT 5",
                    (g.user["id"],),
                )
                g._unread_cached = True
            unread_count = g._unread_count
            top_notifications = g._top_notifications

        return {
            "app_name": "StudyMate",
            "current_year": datetime.now().year,
            "user_settings": settings,
            "unread_notifications_count": unread_count,
            "top_notifications": top_notifications,
            "notes_types": {
                "short": "Short Notes",
                "detailed": "Detailed Notes",
                "topic_wise": "Topic-wise Notes",
                "definitions": "Important Definitions",
                "key_points": "Key Points",
                "exam_prep": "Exam Preparation Notes",
            },
            "question_types_meta": {
                "mcq": "Multiple Choice (MCQ)",
                "short_answer": "Short Answer",
                "long_answer": "Long Answer",
                "important_exam": "Important Exam Questions",
                "true_false": "True or False",
                "fill_blanks": "Fill in the Blanks",
            },
        }

    # ---------------- Jinja filters ----------------
    @app.template_filter("timeago")
    def timeago_filter(dt):
        if not dt:
            return "never"
        if isinstance(dt, str):
            try:
                dt = datetime.fromisoformat(dt)
            except ValueError:
                return dt
        now = datetime.now()
        diff = now - dt
        secs = int(diff.total_seconds())
        if secs < 45:
            return "just now"
        if secs < 3600:
            return f"{max(1, secs // 60)} min ago"
        if secs < 86400:
            hrs = secs // 3600
            return f"{hrs} hour{'s' if hrs != 1 else ''} ago"
        if secs < 86400 * 7:
            days = secs // 86400
            return f"{days} day{'s' if days != 1 else ''} ago"
        return dt.strftime("%d %b %Y")

    @app.template_filter("filesize")
    def filesize_filter(num_bytes):
        try:
            size = float(num_bytes or 0)
        except (TypeError, ValueError):
            return "0 KB"
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return "0 KB"

    @app.template_filter("duration")
    def duration_filter(seconds):
        secs = max(0, int(seconds or 0))
        if secs < 60:
            return f"{secs}s"
        mins = secs // 60
        if mins < 60:
            return f"{mins}m"
        hrs = mins // 60
        rem = mins % 60
        return f"{hrs}h {rem}m" if rem else f"{hrs}h"

    @app.template_filter("datefmt")
    def datefmt_filter(dt, fmt="%d %b %Y"):
        if not dt:
            return "—"
        if isinstance(dt, (datetime, date)):
            return dt.strftime(fmt)
        return str(dt)

    @app.template_filter("opt_letter")
    def opt_letter_filter(idx):
        try:
            i = int(idx)
            if 0 <= i < 26:
                return chr(65 + i)
        except (TypeError, ValueError):
            pass
        return "-"

    @app.template_filter("timefmt")
    def timefmt_filter(value, fmt="%H:%M"):
        if value is None or value == "":
            return ""
        from datetime import time, timedelta
        if isinstance(value, timedelta):
            total = int(value.total_seconds())
            hrs, rem = divmod(total, 3600)
            mins = rem // 60
            dt = datetime(2000, 1, 1, hrs % 24, mins)
            return dt.strftime(fmt)
        if isinstance(value, time):
            return value.strftime(fmt)
        if isinstance(value, datetime):
            return value.strftime(fmt)
        s = str(value)
        try:
            return datetime.strptime(s[:8], "%H:%M:%S").strftime(fmt)
        except ValueError:
            return s[:5]

    @app.template_filter("initials")
    def initials_filter(name):
        if not name:
            return "SM"
        parts = [p for p in str(name).split() if p]
        if not parts:
            return "SM"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    @app.template_global("url_with_page")
    def url_with_page(page, extra=None):
        args = request.args.to_dict()
        args.update(extra or {})
        args["page"] = page
        view_args = dict(request.view_args or {})
        view_args.update(args)
        return url_for(request.endpoint, **view_args)

    # ---------------- CSRF & Error handling ----------------
    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        msg = "Your form session token is missing or has expired. Please refresh the page and try again."
        if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": msg}), 400
        return render_template("errors/generic.html", code=400, title="Form Security Check Failed", message=msg), 400

    @app.errorhandler(RequestEntityTooLarge)
    def handle_large_upload(e):
        mb = app.config.get("MAX_UPLOAD_MB", 16)
        msg = f"The uploaded file exceeds the maximum allowed size of {mb} MB."
        if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "error": msg}), 413
        flash(msg, "danger")
        return render_template("errors/generic.html", code=413, title="File Too Large", message=msg), 413

    @app.errorhandler(HTTPException)
    def handle_http_exception(e):
        code = e.code or 500
        if request.path.startswith("/api/") or request.is_json:
            return jsonify({"ok": False, "error": e.description or e.name}), code
        return render_template("errors/generic.html", code=code, title=e.name, message=e.description), code

    @app.errorhandler(Exception)
    def handle_unexpected_exception(e):
        if isinstance(e, HTTPException):
            return handle_http_exception(e)
        app.logger.exception("Unhandled application error: %s", e)
        msg = "An unexpected error occurred. Our team has been notified. Please try again."
        if request.path.startswith("/api/") or request.is_json:
            return jsonify({"ok": False, "error": msg}), 500
        return render_template("errors/generic.html", code=500, title="Something Went Wrong", message=msg), 500

    # ---------------- Blueprints ----------------
    from .blueprints import (
        admin, api, auth, chat, dashboard, documents, main, notes,
        planner, progress, profile, questions, quizzes, settings,
    )

    app.register_blueprint(main.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(dashboard.bp)
    app.register_blueprint(documents.bp)
    app.register_blueprint(chat.bp)
    app.register_blueprint(notes.bp)
    app.register_blueprint(questions.bp)
    app.register_blueprint(quizzes.bp)
    app.register_blueprint(planner.bp)
    app.register_blueprint(progress.bp)
    app.register_blueprint(profile.bp)
    app.register_blueprint(settings.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(api.bp)

    # ---------------- CLI commands ----------------
    @app.cli.command("init-db")
    def init_db_command():
        """Apply database/schema.sql and ensure a default admin account exists."""
        from scripts.db_tools import apply_schema, ensure_admin

        db_name = app.config["DB_NAME"]
        apply_schema(
            host=app.config["DB_HOST"], port=app.config["DB_PORT"],
            user=app.config["DB_USER"], password=app.config["DB_PASSWORD"],
            db_name=db_name,
        )
        ensure_admin(app)
        click.echo(f"Database '{db_name}' initialized and admin ensured.")

    @app.cli.command("seed-demo")
    def seed_demo_command():
        """Seed demo admin, demo student, and sample study data."""
        from scripts.seed_demo import seed_demo_data

        summary = seed_demo_data(app)
        click.echo(f"Demo data ready: {summary}")

    # Auto-create default admin on startup when enabled (non-fatal if DB offline)
    if app.config.get("AUTO_CREATE_ADMIN"):
        with app.app_context():
            try:
                from scripts.db_tools import ensure_admin

                ensure_admin(app)
            except Exception as exc:
                app.logger.warning("Could not ensure default admin at startup (DB may not be running yet): %s", exc)

    return app
