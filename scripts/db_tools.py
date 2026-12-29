"""Database initialization and admin bootstrap helpers."""
import re
from pathlib import Path

import pymysql
from werkzeug.security import generate_password_hash

from config import BASE_DIR

SCHEMA_PATH = BASE_DIR / "database" / "schema.sql"
TABLES_IN_DROP_ORDER = [
    "admin_logs", "notifications", "study_tasks", "quiz_attempts", "quiz_questions",
    "quizzes", "generated_questions", "generated_notes", "chat_messages", "chat_sessions",
    "document_chunks", "documents", "password_resets", "user_settings", "subjects",
    "study_sessions", "announcements", "activity_logs", "users",
]


def split_sql_statements(sql_text):
    # Strip single-line comments and split on semicolons (schema contains pure DDL)
    no_comments = re.sub(r"^\s*--.*$", "", sql_text, flags=re.M)
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def apply_schema(host, port, user, password, db_name, charset="utf8mb4"):
    """Create the target database if needed and apply all tables from schema.sql."""
    conn = pymysql.connect(host=host, port=int(port), user=user, password=password or "", charset=charset, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            cur.execute(f"USE `{db_name}`")
            statements = split_sql_statements(SCHEMA_PATH.read_text(encoding="utf-8"))
            for stmt in statements:
                upper = stmt.upper()
                if (
                    upper.startswith("CREATE DATABASE")
                    or upper.startswith("USE ")
                    or upper.startswith("DROP TABLE")
                    or upper.startswith("SET FOREIGN_KEY_CHECKS")
                ):
                    continue
                if upper.startswith("CREATE TABLE") and "IF NOT EXISTS" not in upper[:40]:
                    stmt = re.sub(r"^CREATE TABLE\s+", "CREATE TABLE IF NOT EXISTS ", stmt, count=1, flags=re.I)
                cur.execute(stmt)
            cur.execute("SHOW TABLES")
            tables = sorted(row[0] for row in cur.fetchall())
        return tables
    finally:
        conn.close()


def reset_database(host, port, user, password, db_name):
    """Drop all StudyMate tables in the target database (used by tests and clean resets)."""
    conn = pymysql.connect(
        host=host, port=int(port), user=user, password=password or "",
        database=db_name, charset="utf8mb4", autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            for t in TABLES_IN_DROP_ORDER:
                cur.execute(f"DROP TABLE IF EXISTS `{t}`")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    finally:
        conn.close()


def ensure_admin(app):
    """Create the configured default admin account if it does not already exist."""
    from app.db import fetch_one, tx

    with app.app_context():
        email = (app.config.get("ADMIN_EMAIL") or "admin@studymate.com").strip().lower()
        username = (app.config.get("ADMIN_USERNAME") or "admin").strip().lower()
        password = app.config.get("ADMIN_PASSWORD") or "Admin@123"
        full_name = "StudyMate Administrator"

        existing = fetch_one("SELECT id FROM users WHERE email = %s OR username = %s", (email, username))
        if existing:
            return existing["id"]

        with tx() as cur:
            cur.execute(
                """INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified)
                   VALUES (%s, %s, %s, %s, 'admin', 1, 1)""",
                (full_name, username, email, generate_password_hash(password)),
            )
            admin_id = cur.lastrowid
            cur.execute("INSERT INTO user_settings (user_id) VALUES (%s)", (admin_id,))
            cur.execute(
                "INSERT INTO notifications (user_id, title, message, type) VALUES (%s, %s, %s, 'system')",
                (admin_id, "Welcome to StudyMate Admin", "Your administrator account is ready. Manage students, documents, quizzes and platform content from here.",),
            )
        return admin_id


def ensure_student_settings_and_welcome(cur, user_id):
    cur.execute("INSERT INTO user_settings (user_id) VALUES (%s)", (user_id,))
    cur.execute(
        "INSERT INTO notifications (user_id, title, message, type, link_url) VALUES (%s, %s, %s, 'info', '/documents')",
        (user_id, "Welcome to StudyMate! 🎓", "Upload your first PDF in My Documents to unlock AI chat, smart notes, practice questions, and quizzes."),
    )
