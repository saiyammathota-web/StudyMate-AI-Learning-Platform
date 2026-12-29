"""Security utilities: authentication decorators, input validation, rate limiting, audit logs."""
import hashlib
import hmac
import re
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    current_app, flash, has_request_context, jsonify, redirect, request, session, url_for,
)

from .db import fetch_one, insert

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,30}$")


def wants_json():
    return (
        request.is_json
        or request.path.startswith("/api/")
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.accept_mimetypes.best == "application/json"
    )


def client_ip():
    # Respect X-Forwarded-For first hop only if explicitly behind proxy; default to remote_addr
    if not has_request_context():
        return "cli"
    return (request.remote_addr or "unknown")[:45]


def clean_str(value, max_len=255, default=""):
    if value is None:
        return default
    value = str(value).strip()
    if len(value) > max_len:
        value = value[:max_len]
    return value


def parse_int(value, default=0, min_val=None, max_val=None):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if min_val is not None and n < min_val:
        return min_val
    if max_val is not None and n > max_val:
        return max_val
    return n


def normalize_enum(value, allowed, default):
    if value is None:
        return default
    v = str(value).strip().lower()
    return v if v in allowed else default


def validate_email(email):
    return bool(email and len(email) <= 150 and EMAIL_RE.match(email))


def validate_username(username):
    return bool(username and USERNAME_RE.match(username))


def password_errors(password):
    """Return a list of password policy violations (empty list means valid)."""
    errors = []
    if not password or len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    if password and len(password) > 128:
        errors.append("Password must be at most 128 characters long.")
    if password and not re.search(r"[A-Z]", password):
        errors.append("Password must include at least one uppercase letter.")
    if password and not re.search(r"[a-z]", password):
        errors.append("Password must include at least one lowercase letter.")
    if password and not re.search(r"\d", password):
        errors.append("Password must include at least one number.")
    return errors


def hash_otp(otp):
    key = current_app.config["SECRET_KEY"].encode("utf-8")
    return hmac.new(key, str(otp).encode("utf-8"), hashlib.sha256).hexdigest()


def safe_next_url(target):
    """Only allow relative same-origin paths to prevent open-redirect attacks."""
    if not target or not isinstance(target, str):
        return None
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    if target.startswith("/auth/") and target not in ("/auth/login",):
        return None
    return target


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        from flask import g
        user = getattr(g, "user", None)
        if user is None:
            if wants_json():
                return jsonify({"ok": False, "error": "Authentication required. Please log in."}), 401
            flash("Please log in to access your StudyMate account.", "info")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        from flask import g
        user = getattr(g, "user", None)
        if user is None:
            if wants_json():
                return jsonify({"ok": False, "error": "Authentication required. Please log in."}), 401
            flash("Please log in with an administrator account.", "info")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        if user["role"] != "admin":
            if wants_json():
                return jsonify({"ok": False, "error": "Administrator access required."}), 403
            flash("Access denied: the admin area is restricted to administrators only.", "danger")
            return redirect(url_for("dashboard.index"))
        return view(*args, **kwargs)

    return wrapped


def record_activity(action_type, description, user_id=None):
    """Persist an activity log entry safely without breaking the main request on failure."""
    try:
        insert(
            "INSERT INTO activity_logs (user_id, action_type, description, ip_address) VALUES (%s, %s, %s, %s)",
            (user_id, clean_str(action_type, 60), clean_str(description, 300), client_ip()),
        )
    except Exception:
        current_app.logger.exception("Failed to record activity log")


def check_rate_limit(action_type, limit=5, window_seconds=600, per_ip=True):
    """DB-backed rate limiter (persists across processes/workers).

    Returns True if the caller is within the allowed limit.
    """
    cutoff = datetime.now() - timedelta(seconds=window_seconds)
    if per_ip:
        row = fetch_one(
            "SELECT COUNT(*) AS c FROM activity_logs WHERE action_type = %s AND ip_address = %s AND created_at >= %s",
            (f"rl:{action_type}"[:60], client_ip(), cutoff),
        )
    else:
        row = fetch_one(
            "SELECT COUNT(*) AS c FROM activity_logs WHERE action_type = %s AND created_at >= %s",
            (f"rl:{action_type}"[:60], cutoff),
        )
    count = row["c"] if row else 0
    if count >= limit:
        return False
    record_activity(f"rl:{action_type}"[:60], f"Rate-limited event: {action_type}")
    return True


def log_admin_action(action, target_type=None, target_id=None, details=None):
    from flask import g

    admin_id = g.user["id"] if getattr(g, "user", None) else None
    try:
        insert(
            "INSERT INTO admin_logs (admin_id, action, target_type, target_id, details, ip_address) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (admin_id, clean_str(action, 100), clean_str(target_type, 50, None) if target_type else None,
             str(target_id)[:64] if target_id is not None else None,
             clean_str(details, 1000, None) if details else None, client_ip()),
        )
    except Exception:
        current_app.logger.exception("Failed to write admin log")


def detect_image_extension(stream):
    """Validate uploaded avatar by magic bytes (not just extension)."""
    header = stream.read(32)
    stream.seek(0)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):
        return "gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    return None


def add_notification(user_id, title, message, ntype="info", link_url=None):
    allowed_types = {"info", "reminder", "exam", "quiz", "system", "success"}
    if ntype not in allowed_types:
        ntype = "info"
    return insert(
        "INSERT INTO notifications (user_id, title, message, type, link_url) VALUES (%s, %s, %s, %s, %s)",
        (user_id, clean_str(title, 200), clean_str(message, 2000), ntype, clean_str(link_url, 300, None) if link_url else None),
    )
