# StudyMate – AI-Powered Smart Learning Platform

StudyMate is a full-stack web application that turns a student's PDF lecture notes into an interactive study workspace: grounded PDF chat with page citations, six formats of AI notes, six types of practice questions, timed auto-graded MCQ quizzes, a study planner, progress analytics, and a complete administrator console.

Built with **Python Flask**, **MySQL / MariaDB**, **Bootstrap 5**, **Chart.js**, **PyPDF**, and the **Google Gemini API** (`google-genai` SDK), with a built-in **offline local extractive fallback** so every feature works end-to-end even without an API key.

---

## Table of Contents

- [Features](#features)
- [Tech Stack](#tech-stack)
- [Pages & Routes](#pages--routes)
- [Project Structure](#project-structure)
- [Database Schema](#database-schema)
- [Quick Start (Windows / XAMPP)](#quick-start-windows--xampp)
- [Configuration (`.env`)](#configuration-env)
  - [Google Gemini API Setup](#google-gemini-api-setup)
  - [SMTP Email / OTP Setup](#smtp-email--otp-setup)
- [AI Engine Behavior (Gemini vs. Local Fallback)](#ai-engine-behavior-gemini-vs-local-fallback)
- [Demo Accounts & Seed Data](#demo-accounts--seed-data)
- [Testing & Verification](#testing--verification)
- [Security Architecture](#security-architecture)
- [Deployment](#deployment)
- [Verification Scope & Known Limitations](#verification-scope--known-limitations)

---

## Features

### For Students
- **Authentication & Account Security**
  - Registration, login (by email or username), logout, session regeneration on login.
  - Forgot password via **6-digit email OTP** (HMAC-SHA256 hashed at rest, 10-minute expiry, 5-attempt lockout, single-use reset token, invalidates all other active sessions on reset).
  - Password strength rules (8–128 characters with uppercase, lowercase, and digit), DB-backed per-IP rate limiting on login (30 attempts / 10 min), registration (20 accounts / hour), forgot-password requests (10 / 15 min), and OTP resends (6 / 10 min), plus CSRF protection on every POST.
- **My Documents (PDF Manager)**
  - Upload single or multiple PDFs (up to 10 files per request, each up to 16 MB by default, configurable via `MAX_UPLOAD_MB`).
  - Strict validation: extension + PDF magic bytes (`%PDF-` within the first 1024 bytes), PyPDF parse check, max 1000 pages, rejects password-protected/encrypted PDFs, corrupt files, and scanned/image-only PDFs with no extractable text layer.
  - Per-page text extraction stored in `document_chunks` for page-accurate retrieval and citations.
  - Search by title/filename/description, filter by subject, sort, inline PDF preview, owner-only download/preview/delete, metadata editing, and one-click "Chat with AI".
  - PDFs are stored **outside `static/`** under UUID filenames (`instance/uploads/documents/`) and served only after an ownership check.
- **AI PDF Chatbot**
  - Chat with one specific PDF, all PDFs in a subject, or all your PDFs.
  - Grounded answers using retrieved chunks from your PDFs with clickable **page-number source citations** that open the PDF preview at that page.
  - Follow-up questions with conversation context, chat history sidebar, rename, new chat with same PDF, quick document switching, and persistent message history.
  - **Honest refusals**: questions outside the PDF scope are answered with an explicit "not available in the uploaded PDF document(s)" message rather than hallucinated facts.
- **AI Notes Generator (6 formats)**
  - `Short Notes`, `Detailed Notes`, `Topic-wise Notes`, `Definitions`, `Key Points`, and `Exam Preparation`.
  - Choose a specific PDF or all your PDFs, optional topic focus, custom title, and subject.
  - Edit generated notes inline (Markdown supported, sanitized with `bleach` against XSS) and download as **PDF, Markdown (`.md`), or plain text (`.txt`)**.
- **Question Generator (6 types)**
  - `MCQ`, `Short Answer`, `Long Answer`, `Important Exam Questions`, `True / False`, and `Fill in the Blanks`.
  - Filter by topic, difficulty (`easy`, `medium`, `hard`), and question type(s).
  - Shows model answer, explanation, and marks per question; filter and search saved batches; export to **PDF / Markdown / TXT**.
  - Select multiple MCQs via checkboxes and **convert them directly into a playable quiz** (preserving 4 options, correct answer index, and explanations).
- **Quiz Section**
  - Generate custom MCQ quizzes by PDF/topic, number of questions (1–25), duration (1–120 min), difficulty, and pass percentage.
  - 4 options per question; **correct answers and explanations are never sent to the browser before submission**.
  - Server-anchored countdown timer (`started_at` persisted in DB) with JS auto-submit at `00:00`, local draft backup, question navigator palette, previous/next navigation, and answered progress bar.
  - Automatic grading with marks, percentage, pass/fail badge, per-question review with correct answer and explanation **only after submission**, attempt history, and per-quiz performance chart.
- **Study Planner**
  - Subjects with color, target hours, and exam dates; tasks with due date/time, priority, type (`study`, `revision`, `practice`, `exam_prep`), and estimated minutes.
  - Daily/weekly views (Today, Upcoming, Completed, Pending, All), daily goal tracking, one-click complete/pending toggle, edit/delete with confirmation.
  - Email reminder button (sends an email digest of today's tasks when SMTP is configured, otherwise shows a clear configuration notice).
- **My Progress**
  - Automatic study-time tracking (throttled heartbeat API) + manual study-time logging (clamped 1–720 minutes per entry).
  - Chart.js visualizations for weekly study time, quiz score trends, and subject-wise study distribution; streaks, badges, totals, and recent quiz results.
- **Profile & Settings**
  - Update personal & academic details (full name, username, email, phone, college, course, semester, bio) with duplicate email/username checks.
  - Profile picture upload (PNG, JPG, GIF, WebP — verified by magic bytes **and** full Pillow decode; max 3 MB configurable) with live preview and automatic cleanup of the old file.
  - Password change requiring current password and invalidating other sessions.
  - Settings: theme (`light`, `dark`, `system`), daily goal minutes, daily task goal, default quiz question count, default notes type, study/email/weekly reminder toggles, reminder time.
  - Notification center: filter by unread/type, mark single/all read, delete single, clear all — strictly scoped to the logged-in user.

### For Administrators
- **Admin Dashboard**: platform-wide KPIs (total/active students, PDFs, quizzes, attempts, notes, study hours), recent activity, and charts.
- **Student Management**: search/filter students, view detailed student profile & learning activity, **suspend / reactivate** accounts (takes effect immediately on the student's next request), promote/demote roles, reset a student's password, delete a student (cascades DB rows **and deletes uploaded PDF/avatar files**).
  - Safety guards prevent self-suspension, self-demotion, self-deletion, and removing the last administrator.
- **Content & Quiz Moderation**:
  - Browse/search/download/delete any student's uploaded PDFs.
  - View any quiz with answers/explanations (moderation view) and delete quizzes.
  - Publish, edit, unpublish, and delete **announcements** with audience targeting and optional notifications to active students.
- **Audit & Activity Logs**: filterable admin audit log (`admin_logs`) and platform activity feed (`activity_logs`, excluding internal rate-limit buckets).

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+ (tested on 3.14), Flask 3, Flask-WTF (CSRF), Werkzeug security |
| Database | MySQL 8+ or MariaDB 10.4+ via **PyMySQL** (hand-written SQL, `%s` parameterized queries, connection pooling per request context, transaction helper `tx()`) |
| AI | Official `google-genai` SDK (default model `gemini-2.5-flash`, JSON response mode + schema validation/retry) + local extractive NLP fallback |
| PDF | `PyPDF` (text extraction & encryption detection), `fpdf2` (PDF exports & sample PDFs) |
| Rendering / XSS safety | `Markdown` + `bleach` (sanitizes generated/edited Markdown HTML) |
| Images | `Pillow` (avatar decode & format verification) |
| Frontend | HTML5, custom CSS (`style.css`), vanilla JS (`main.js`, `chat.js`, `quiz.js`), **Bootstrap 5**, **Bootstrap Icons**, **Chart.js** |
| Offline assets | Bootstrap CSS/JS, Bootstrap Icons CSS + **fonts** (`css/fonts/*.woff2`, `.woff`), and Chart.js are vendored in `app/static/vendor/` — **no CDN or internet connection needed** for UI |
| WSGI / Testing | Waitress (Windows & cross-platform production server), Gunicorn (Linux production server), Pytest, Playwright (optional browser E2E) |

---

## Pages & Routes

| # | Page | Main URL | Endpoint |
|---|------|----------|----------|
| 1 | Landing | `/` | `main.landing` |
| 2 | About Us | `/about` | `main.about` |
| 3 | Login | `/auth/login` | `auth.login` |
| 4 | Registration | `/auth/register` | `auth.register` |
| 5 | Forgot Password (request → OTP verify → reset) | `/auth/forgot-password`, `/auth/verify-otp`, `/auth/reset-password` | `auth.forgot_password`, `auth.verify_otp`, `auth.reset_password` |
| 6 | Student Dashboard | `/dashboard/` | `dashboard.index` |
| 7 | My Documents (+ `/documents/<id>`, `/preview`) | `/documents/` | `documents.index`, `documents.detail`, `documents.preview` |
| 8 | AI PDF Chatbot (+ `/chat/<session_id>`) | `/chat/` | `chat.index`, `chat.view_session` |
| 9 | AI Notes Generator (+ `/notes/<id>` detail/edit/download) | `/notes/` | `notes.index`, `notes.detail` |
| 10 | Question Generator | `/questions/` | `questions.index` |
| 11 | Quiz Section (+ `/quizzes/<id>` detail, `/quizzes/attempt/<aid>/take`, `/quizzes/attempt/<aid>/result`) | `/quizzes/` | `quizzes.index`, `quizzes.detail`, `quizzes.take`, `quizzes.result` |
| 12 | Study Planner | `/planner/` | `planner.index` |
| 13 | My Progress | `/progress/` | `progress.index` |
| 14 | User Profile | `/profile/` | `profile.index` |
| 15 | Settings (+ `/settings/notifications`) | `/settings/` | `settings.index`, `settings.notifications` |
| 16 | Admin Dashboard (+ `/admin/students`, `/admin/documents`, `/admin/quizzes`, `/admin/activity`, `/admin/content`, `/admin/logs`) | `/admin/` | `admin.index` |

JSON / fetch endpoints live under `/api/*` (`/api/heartbeat` — also aliased at `/api/study-time`, `/api/notifications`, `/api/notifications/read-all`, etc.), `/progress/api/charts`, `/settings/api/theme`, and blueprint-specific POST handlers; API callers receive JSON errors (`401` unauthenticated, `403` forbidden, `400` validation error, `503` AI unavailable) when sending `Accept: application/json` or `X-Requested-With: XMLHttpRequest`. There is also a public health check at `GET /health` (`{"status": "ok", "database": "connected"}` → 200, or `503` if the DB is unreachable).

---

## Project Structure

```text
StudyMate/
├── app/
│   ├── __init__.py              # Application factory, lifecycle hooks, security headers, CLI, error handlers
│   ├── db.py                    # PyMySQL connection management, fetch_one/fetch_all/insert/update/tx/Pagination
│   ├── extensions.py            # Flask-WTF CSRFProtect instance
│   ├── security.py              # Password/field validators, auth decorators, rate limits, activity & notifications
│   ├── blueprints/              # 14 blueprints (main, auth, dashboard, documents, chat, notes, questions,
│   │                            #   quizzes, planner, progress, profile, settings, admin, api)
│   ├── services/
│   │   ├── ai_service.py        # Gemini client (_call_gemini), JSON schemas, retry, local extractive fallback
│   │   ├── pdf_service.py       # PDF upload validation, text extraction, chunking, safe storage, avatar verification
│   │   ├── retrieval.py         # TF-IDF / lexical similarity ranking of PDF chunks for grounded RAG context
│   │   ├── document_chunks.py   # Ownership-checked chunk gathering for notes/questions/quizzes
│   │   ├── quiz_service.py      # Quiz serialization (no answers pre-submit), grading, review payload
│   │   ├── analytics.py         # Study-time logging, streaks, chart series aggregation
│   │   ├── export_service.py    # PDF / Markdown / TXT download builder (fpdf2)
│   │   └── mail_service.py      # SMTP email delivery with graceful development logging fallback
│   ├── static/
│   │   ├── css/style.css        # Design system, dark/light themes, cards, animations, responsive sidebar
│   │   ├── js/{main,chat,quiz}.js
│   │   ├── img/{logo.svg,favicon.svg}
│   │   └── vendor/              # Offline Bootstrap 5, Bootstrap Icons (+ fonts), Chart.js
│   └── templates/               # 40 Jinja2 templates (base, layouts, public, auth, student, admin pages)
├── database/
│   └── schema.sql               # Full MySQL/MariaDB DDL for all 19 tables (InnoDB, utf8mb4, PKs, FKs, indexes)
├── scripts/
│   ├── db_tools.py              # apply_schema, reset_database, ensure_admin helpers
│   ├── init_db.py               # CLI database initializer (--reset optional) + default admin bootstrap
│   ├── seed_demo.py             # Seeds demo student, real 3-page PDFs, notes, questions, quizzes, planner
│   ├── create_admin.py          # CLI tool to create additional admin accounts
│   └── e2e_browser.py           # Real-browser Playwright E2E suite (Chrome/Edge) against a live Waitress server
├── tests/
│   ├── conftest.py              # Session app fixture on `studymate_test_db`, per-test DB & upload cleanup, fixtures
│   ├── utils.py                 # PDF builders, CSRF/post/upload helpers, force_login
│   ├── test_auth.py             # Auth, roles, sessions, OTP flow, expiry, lockout, rate limits, CSRF
│   ├── test_documents_chat.py   # PDF validation edge cases, CRUD, search, cross-user 404s, chat & citations
│   ├── test_notes_questions_quizzes.py  # All note/question types, exports, convert-to-quiz, quiz integrity & timer
│   ├── test_planner_progress_profile_settings.py  # Planner, progress, heartbeat, profile/avatar, settings
│   └── test_admin_security.py   # Admin RBAC, suspend/reactivate, cascades, content, announcements, logs, headers
├── config.py                    # Config classes (Config, DevelopmentConfig, TestingConfig, ProductionConfig)
├── run.py                       # Development entry point (`python run.py`)
├── wsgi.py                      # Production WSGI entry point (`wsgi:app` for waitress / gunicorn)
├── requirements.txt             # Runtime Python dependencies
├── requirements-dev.txt         # Development/test dependencies (pytest, playwright)
├── pytest.ini                   # Pytest configuration
├── .env.example                 # Complete documented environment variable template
└── .gitignore                   # Excludes .venv/, .env, instance/uploads, caches, logs
```

---

## Database Schema

Database name: **`studymate_db`** (charset `utf8mb4`, collation `utf8mb4_unicode_ci`, InnoDB engine with foreign keys and indexes).

**19 tables in total** — 13 required core tables plus 6 supporting tables:

| Group | Tables |
|---|---|
| Core (13) | `users`, `documents`, `document_chunks`, `chat_sessions`, `chat_messages`, `generated_notes`, `generated_questions`, `quizzes`, `quiz_questions`, `quiz_attempts`, `study_tasks`, `notifications`, `admin_logs` |
| Supporting (6) | `password_resets` (OTP hashes, attempts, expiry), `user_settings` (per-user preferences), `subjects` (planner subjects & exam dates), `study_sessions` (study-time logs), `announcements` (admin notices), `activity_logs` (user activity feed & rate-limit buckets) |

Key relationships:
- Every student-owned table (`documents`, `chat_sessions`, `generated_notes`, `generated_questions`, `quizzes`, `quiz_attempts`, `study_tasks`, `notifications`, `user_settings`, `subjects`, `study_sessions`) carries a `user_id` foreign key to `users.id` with `ON DELETE CASCADE`.
- Optional document links on `generated_notes`, `generated_questions`, `quizzes`, and `study_sessions` use `ON DELETE SET NULL` (deleting a PDF keeps previously generated notes, questions, quizzes, and study-time logs), while `study_tasks.subject_id` is also `ON DELETE SET NULL`.
- `document_chunks` → `documents` (`ON DELETE CASCADE`); `chat_messages` → `chat_sessions` and `users` (`ON DELETE CASCADE`); `quiz_questions` and `quiz_attempts` → `quizzes`; `subjects.user_id` scopes planner subjects per student. There are **26 foreign key constraints** across the 19 tables.
- Indexes on foreign keys, `status`, `created_at`, and lookup columns keep student dashboards and admin queries fast.

---

## Quick Start (Windows / XAMPP)

### Prerequisites
- **Python 3.11+** (`python --version`)
- **MySQL 8+** or **MariaDB 10.4+** — XAMPP's MySQL/MariaDB works out of the box. Start MySQL from the XAMPP Control Panel (or run `C:\xampp\mysql\bin\mysqld.exe`).

### 1. Create and activate a virtual environment

From the project root (`C:\Users\USER\StudyMate`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

> On Linux/macOS activate with `source .venv/bin/activate`.

### 2. Configure environment variables

```powershell
Copy-Item .env.example .env
```

The defaults in `.env.example` match a default XAMPP installation (`DB_USER=root`, empty `DB_PASSWORD`, `DB_NAME=studymate_db`). Edit `.env` if your MySQL password differs. **Set a strong `SECRET_KEY`**:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Paste the output as `SECRET_KEY=...` in `.env`.

### 3. Create the database tables

**Option A — Python CLI (recommended, non-destructive):**
```powershell
python scripts\init_db.py
```
This creates `studymate_db` if it does not exist, applies all 19 tables from `database/schema.sql` (`CREATE TABLE IF NOT EXISTS`), and ensures the default admin exists. Add `--reset` only if you want to **drop and recreate** all tables.

**Option B — MySQL CLI or phpMyAdmin (clean-slate import):**
```powershell
# MySQL CLI
C:\xampp\mysql\bin\mysql.exe -u root -p -e "source database/schema.sql"
```
Or open **phpMyAdmin → SQL tab** and paste/run `database/schema.sql`.

> **Important:** `database/schema.sql` contains `CREATE DATABASE IF NOT EXISTS studymate_db`, `USE studymate_db`, and `DROP TABLE IF EXISTS` statements. Importing it resets all 19 tables inside `studymate_db` (it never touches any other database). Use `scripts/init_db.py` without `--reset` when you want non-destructive migration of an existing database. Never run `schema.sql` against a database whose data you want to keep — in particular never run it against `studymate_test_db`.

### 4. (Optional but recommended) Seed demo data

```powershell
python scripts\seed_demo.py
```
Or via Flask CLI: `flask --app run.py seed-demo`.

This creates:
- Demo student **`student@studymate.com` / `Student@123`**
- Ensures admin **`admin@studymate.com` / `Admin@123`** exists
- Generates and uploads **2 real 3-page sample PDFs** (Photosynthesis & Plant Energetics; Relational Database Systems and Normalization) into `instance/uploads/documents/` and populates `documents` + `document_chunks` via the real PDF pipeline
- Generates sample notes, practice questions, quizzes (+ a completed attempt), planner subjects/tasks with exam dates, and study-session logs.

### 5. Run the application

```powershell
python run.py
```
Open **http://localhost:5000** in your browser. For a non-debug local server, use Waitress (see [Deployment](#deployment)).

### Adding more administrators

```powershell
python scripts\create_admin.py --email admin2@example.com --username admin2 --password "StrongPass@123"
```
Omit flags for interactive prompts.

---

## Configuration (`.env`)

All settings are read from environment variables (loaded automatically from `.env` via `python-dotenv`).

| Variable | Default | Description |
|---|---|---|
| `FLASK_ENV` | `development` | `development`, `testing`, or `production` (selects config class) |
| `FLASK_DEBUG` | `1` | Enables Flask debug reloader in `python run.py` (never enable in production) |
| `SECRET_KEY` | dev fallback string | Flask session/CSRF signing key. **Production refuses to start** with the built-in insecure default when `DEBUG=False` and `TESTING=False`. |
| `HOST` / `PORT` | `0.0.0.0` / `5000` | Bind address and port for `python run.py` |
| `SESSION_COOKIE_SECURE` | `false` (`true` in `ProductionConfig`) | Set to `true` when serving exclusively over HTTPS |
| `PERMANENT_SESSION_HOURS` | `12` | Lifetime of a persistent login session |
| `DB_HOST`, `DB_PORT` | `127.0.0.1`, `3306` | MySQL/MariaDB host and port |
| `DB_USER`, `DB_PASSWORD` | `root`, `` (empty) | MySQL credentials |
| `DB_NAME` | `studymate_db` | Application database name |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | empty | Google AI Studio API key for Gemini |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model name |
| `AI_TIMEOUT_SECONDS` | `60` | Per-request timeout for Gemini API calls |
| `ALLOW_LOCAL_AI_FALLBACK` | `true` | When `true`, fall back to local extractive engine if Gemini is missing/fails. Set `false` for strict Gemini-only mode (AI routes return `503` with a clear message when Gemini is unavailable). |
| `MAIL_SERVER` | empty | SMTP host (e.g. `smtp.gmail.com`). Empty = dev mode (no real email sent). |
| `MAIL_PORT` | `587` | SMTP port |
| `MAIL_USE_TLS` / `MAIL_USE_SSL` | `true` / `false` | STARTTLS on port 587 (`true`) or implicit SSL on port 465 (`MAIL_USE_SSL=true`, `MAIL_USE_TLS=false`) |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | empty | SMTP login and **App Password** |
| `MAIL_DEFAULT_SENDER` | `MAIL_USERNAME` | From address |
| `UPLOAD_ROOT` | `instance/uploads` | Storage root for `documents/` and `avatars/` (outside `static/`) |
| `MAX_UPLOAD_MB` | `16` | Per-PDF max size in MB, and also drives Flask `MAX_CONTENT_LENGTH` (total HTTP request body cap in MB). To upload 10 large PDFs in a single batch, either raise `MAX_UPLOAD_MB` (e.g. `80`) or upload in smaller batches. |
| `MAX_AVATAR_MB` | `3` | Max profile picture size in MB |
| `ADMIN_EMAIL`, `ADMIN_USERNAME`, `ADMIN_PASSWORD` | `admin@studymate.com`, `admin`, `Admin@123` | Default admin credentials created by `ensure_admin` |
| `AUTO_CREATE_ADMIN` | `true` (dev), `false` (`ProductionConfig`) | Ensure default admin exists at app startup (non-fatal if DB offline) |
| `WTF_CSRF_TIME_LIMIT_SECONDS` | `28800` | CSRF token validity (8 hours) |

### Google Gemini API Setup

1. Visit **Google AI Studio**: <https://aistudio.google.com/apikey> and sign in with a Google account.
2. Click **Create API key** and copy it.
3. Put it in `.env`:
   ```dotenv
   GEMINI_API_KEY=your-real-gemini-api-key
   GEMINI_MODEL=gemini-2.5-flash
   ```
4. Restart the Flask server.

Notes:
- `GEMINI_API_KEY` is read **only on the server** from environment variables — never embedded in templates, JS, or committed files (`.env` is in `.gitignore`).
- Generated notes, questions, quizzes, and chat messages store `model_used` (e.g. `gemini-2.5-flash` vs `local-fallback`) and show a badge in the UI so you always know which engine produced the output.
- Gemini responses for structured content are requested in JSON mode and validated (question count, 4 distinct MCQ options, valid `correct_index`, non-empty explanations); invalid responses trigger retry before falling back.

### SMTP Email / OTP Setup

By default `MAIL_SERVER` is empty:
- **Development (`DEBUG=True`)**: forgot-password emails are not sent over the network. Instead the 6-digit OTP is displayed in a yellow **Development Mode** banner on the verify page and logged to the Flask console so you can test the full OTP flow locally without an email account. (Note: the forgot-password flash message itself stays generic — "If an account with that email exists, a 6-digit verification OTP has been generated." — to prevent account enumeration.)
- **Production (`DEBUG=False`) with no SMTP configured (or if SMTP delivery fails)**: the OTP is **never** shown on screen and is **not** written to application logs (only recipient address, subject, and failure reason are logged). Users see the same generic confirmation message; the site administrator should check server logs and configure SMTP.

To send real OTP and reminder emails via **Gmail**:
1. Enable 2-Step Verification on your Google account.
2. Create an **App Password** at <https://myaccount.google.com/apppasswords>.
3. Set in `.env`:
   ```dotenv
   MAIL_SERVER=smtp.gmail.com
   MAIL_PORT=587
   MAIL_USE_TLS=true
   MAIL_USE_SSL=false
   MAIL_USERNAME=youraddress@gmail.com
   MAIL_PASSWORD=your16charapppassword
   MAIL_DEFAULT_SENDER=youraddress@gmail.com
   ```
4. Restart the server and test Forgot Password. Once real emails are sent, the dev OTP banner no longer appears.

---

## AI Engine Behavior (Gemini vs. Local Fallback)

| Scenario | Behavior |
|---|---|
| Valid `GEMINI_API_KEY` set and Gemini reachable | Calls Gemini (`gemini-2.5-flash` by default). Chat uses retrieved page-labeled chunks with strict grounding instructions ("only use provided excerpts, cite `[Page X]`, admit when not in PDF"). Notes, questions, and quizzes use structured JSON schemas validated before saving. `model_used` = model name. |
| No API key / quota exhausted / network error / invalid JSON after retry, and `ALLOW_LOCAL_AI_FALLBACK=true` | Uses built-in local extractive engine (`app/services/ai_service.py` + `retrieval.py`): lexical chunk retrieval (TF-IDF-like scoring) for chat, sentence scoring/clustering for 6 note types, and pattern-based generation for 6 question formats + MCQ distractor construction. Everything is grounded in the actual uploaded PDF text. `model_used` = `local-fallback` (UI badge: "Local Extractive Engine"). |
| `ALLOW_LOCAL_AI_FALLBACK=false` and Gemini fails/unconfigured | Raises `AIUnavailableError`; JSON endpoints return **HTTP 503** with `{"ok": false, "error": "Gemini AI is currently unavailable..."}` (never silently fabricates content). |

---

## Demo Accounts & Seed Data

After running `python scripts\seed_demo.py` (and default `init_db.py`):

| Role | Login Email | Password | Landing After Login |
|---|---|---|---|
| Administrator | `admin@studymate.com` | `Admin@123` | `/admin/` (Admin Dashboard) |
| Student | `student@studymate.com` | `Student@123` | `/dashboard/` (Student Dashboard) |

> **Change default passwords immediately in any shared or production deployment.** Override `ADMIN_PASSWORD` before first initialization, and change the demo student password from the Profile page.

---

## Testing & Verification

### 1. Automated Pytest Suite (49 tests)

Install dev dependencies and run pytest:

```powershell
pip install -r requirements-dev.txt
pytest -q
```

- Tests run against a **separate database `studymate_test_db`** on `127.0.0.1:3306` (user `root`, empty password, matching XAMPP defaults — edit `tests/conftest.py` lines 20–21 if your local MySQL credentials differ).
- The session fixture creates `studymate_test_db` if missing and drops/recreates **only its tables** from `database/schema.sql` via `scripts/db_tools.py` (`apply_schema` strips `USE studymate_db` and `DROP TABLE` statements and targets the test connection's database explicitly).
- Uploads are written to an isolated temp directory (`UPLOAD_ROOT` override), **never** into `instance/uploads`.
- CSRF protection stays **enabled** in tests (`WTF_CSRF_ENABLED=True`) so real CSRF tokens are verified; rate-limit rows and all 19 tables are truncated between tests.
- AI tests exercise both the **local extractive fallback** and **mocked Gemini responses** (patching `AIService._call_gemini`) plus strict-mode `503` behavior.

Covered in the 49 tests:
- Registration, login/logout, role-based redirects, suspended account blocking & live session termination, password change session invalidation, open-redirect protection, SQLi inputs.
- Complete OTP lifecycle (HMAC storage, expiry, 5-attempt lockout, pre-verify reset block, single-use token, session invalidation, dev OTP banner), login & registration rate limiting (HTTP 429), CSRF 400 enforcement.
- PDF upload validation (bad extension, forged magic bytes, empty file, scanned/no-text PDF, encrypted PDF, >limit file with no orphan files on disk), search/filter/sort, CRUD, cross-user `404`s, XSS-safe rendering.
- Grounded PDF chat with page citations, honest out-of-scope replies, mocked Gemini citations, chat CRUD and ownership isolation, strict-mode `503` (user message persisted, no fake assistant reply).
- All 6 note types and all 6 question types, edit/download (`pdf`/`md`/`txt`, `docx`/`xlsx` rejected with 404), multi-checkbox HTML form `question_ids` conversion (regression test) and JSON conversion, foreign-document rejection.
- Quiz pre-submit answer hiding (no `correct_index` or explanation in detail/take HTML), server-anchored timer expiry (`auto_submitted`), grading, score/max/percentage/pass flag, post-submit explanations, idempotent re-submit, cross-user `404`s, cascade delete.
- Planner subject/task CRUD, toggle `completed_at`, cross-user protection, reminder fallback; progress logging, ownership checks, heartbeat seconds clamping; profile update, avatar magic+Pillow decode verification (rejects forged PNG headers, corrupt images, SVG), old avatar cleanup, traversal protection; settings checkboxes/clamps/theme API; notification isolation.
- Admin RBAC (HTML redirects vs `401`/`403` JSON for XHR), suspend→live kick→reactivate, reset password, role changes, self-guards, cascade delete removing files from disk, document/quiz moderation, draft vs published announcements (unchecked `is_published` regression test), activity/log filters, session cookie flags (`HttpOnly`, `SameSite=Lax`), and security headers.

### 2. Real-Browser End-to-End Test (Playwright + Chrome/Edge)

`scripts/e2e_browser.py` starts a real HTTP server (Waitress, `DEBUG=False`) and drives **actual Chrome or Edge** through the UI — clicking buttons, filling forms, uploading files, downloading exports, and observing JavaScript behavior.

Prerequisites:
1. Database initialized and seeded (`python scripts\init_db.py` and `python scripts\seed_demo.py`), because the script logs into the demo admin and demo student accounts (it never deletes them and cleans up its own temporary `browsertest_*` users and their files afterward).
2. Dev dependencies installed: `pip install -r requirements-dev.txt`
3. Chrome or Edge installed (auto-detected). If neither is installed, run `playwright install chromium` once.

Run:
```powershell
python scripts\e2e_browser.py
# Optional flags: --port 5055 --headed
```

What it verifies in a real browser:
- Landing, About, theme toggle + persistence, Forgot Password flow, registration → dashboard.
- Bootstrap dropdown theme switching on dashboard, all sidebar links, PDF upload/search/filter/preview/download.
- Live chatbot Q&A via fetch with citations, honest out-of-scope reply, history persistence after reload, rename modal.
- Notes generation and real PDF/Markdown downloads (file signature verified); MCQ generation, PDF export, multi-select convert-to-quiz.
- Quiz start, live timer ticking (`10:00 → 09:58`), radio selection, next navigation, `confirm()` dialog handling on submit, result scorecard, blocked re-entry to `/take`, and **JS auto-submit at 00:00** (attempt backdated to 56s elapsed).
- Planner subject modal + task add + toggle complete, Chart.js loaded on Progress page, profile update + live avatar preview + upload, settings save, logout.
- Second isolated browser context (different user) gets `404` on every private URL and is redirected away from `/admin/*`.
- Admin login redirect, student search, suspend → **student's active browser session kicked to login immediately**, reactivate, published announcement reaching student's notification center, all 7 admin pages loading.
- Mobile viewport (`390x844`, touch): sidebar drawer open/close and **zero horizontal page overflow** across 10 student pages.
- Asserts **zero uncaught JS page errors**, **zero broken `<img>` elements**, and **zero failed `/static/` asset requests** (including Bootstrap Icons `.woff2`/`.woff` font files).

---

## Security Architecture

- **Password storage**: Werkzeug `generate_password_hash` (PBKDF2/scrypt) + `check_password_hash`; never stored or logged in plain text.
- **Session security**:
  - `session.clear()` on login (prevents session fixation), cryptographically random `SECRET_KEY`.
  - Cookies: `HttpOnly=True`, `SameSite=Lax`, `Secure` controlled by `SESSION_COOKIE_SECURE` (defaults to `true` in `ProductionConfig`).
  - `session_version` column on `users` is checked on every authenticated request. Changing password, resetting via OTP, admin password reset, or admin suspension bumps `session_version` (or sets `is_active=0`), instantly invalidating all other active sessions.
- **CSRF**: Flask-WTF `CSRFProtect` enabled globally (including `TESTING` and `PRODUCTION`). Forms include `csrf_token`; fetch calls send `X-CSRFToken` from `<meta name="csrf-token">`.
- **SQL injection**: 100% of database queries use PyMySQL `%s` parameter binding (dynamic `IN` clauses build matching `%s` placeholder lists). User-supplied sort/order columns are whitelisted via `normalize_enum`.
- **Authorization & multi-tenant isolation**:
  - `@login_required` and `@admin_required` decorators on every protected route; server-side `user_id = %s` filters on every student-owned entity lookup (`get_owned_*` helpers / `WHERE user_id = %s`) returning **404** (not 403) for other users' objects so existence is not leaked.
  - File downloads/previews stream from `UPLOAD_ROOT` after ownership checks with `_safe_join_inside` path containment; avatars use strict filename matching (`secure_filename(name) == name`, no slashes) and `is_relative_to` checks.
  - Admins have separate oversight routes under `/admin/`; student sessions cannot access admin pages or POST actions.
- **Upload safety**:
  - PDFs: extension check, `%PDF-` magic header (within first 1024 bytes), PyPDF open + `is_encrypted` check, non-empty extractable text requirement, 1000-page cap, size cap, maximum 10 files per request, UUID filenames, stored outside `static/`.
  - Avatars: max bytes cap, magic-byte sniffing (`.svg` rejected — prevents stored XSS via SVG scripts), **Pillow `verify()` + `load()` full decode** confirming actual format matches the declared extension and pixel dimensions ≤ 8000×8000 / 40 MP. Old avatar files removed on replacement; deleting a user removes their PDFs and avatar from disk.
- **XSS protection**: Jinja2 auto-escaping everywhere by default; the only `|safe` HTML is Markdown rendered through `Markdown` and sanitized through `bleach` with a strict tag/attribute allowlist. User chat messages are inserted via `textContent` on the client and sanitized on the server. Additional HTTP security headers include `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN` (permits our own PDF preview iframe while blocking external clickjacking), `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and HSTS on HTTPS requests.
- **Quiz & exam integrity**:
  - `correct_index` and `explanation` are never serialized into detail/take pages or JSON until the attempt is graded.
  - Timer is computed from DB `started_at` and quiz `duration_minutes` (with a small submission grace period), not client clocks; expired in-progress attempts are auto-submitted and graded server-side on access.
  - `grade_and_save_attempt` only grades rows currently in `in_progress` status, making submission and auto-submission idempotent (no double grading or answer tampering after submit).
  - `window.QUIZ_CONFIG` contains only attempt/quiz IDs, durations, counts, and URLs — no answer data.
- **Rate limiting & OTP brute-force protection**: DB-backed sliding-window limits (`rl:*` rows in `activity_logs`, counted by `request.remote_addr`) on login (30 attempts / 10 min per IP), registration (20 signups / hour per IP), forgot-password requests (10 / 15 min per IP), and OTP resends (6 / 10 min per IP). Because `request.remote_addr` is used by default, spoofed `X-Forwarded-For` headers cannot bypass rate limits. OTPs are stored as HMAC-SHA256 (keyed by `SECRET_KEY`), expire after 10 minutes, allow max 5 wrong attempts, and are marked `used=1` after a successful reset. Forgot-password responses are generic for unknown emails to prevent account enumeration.
- **Admin safeguards**: cannot suspend, demote, or delete own account; cannot suspend/demote/delete the last active administrator; all admin mutations recorded in `admin_logs` with actor, action, target, and IP.

---

## Deployment

### Production checklist

1. Set `FLASK_ENV=production` in `.env` (`ProductionConfig` sets `DEBUG=False`, `SESSION_COOKIE_SECURE=True` by default, `AUTO_CREATE_ADMIN=False`).
2. Generate a strong random `SECRET_KEY` (`python -c "import secrets; print(secrets.token_hex(32))"`). Starting with the default dev key under `ProductionConfig` raises `RuntimeError` intentionally.
3. Create a dedicated MySQL user with least-privilege permissions on `studymate_db` only (not `root`), set a strong `DB_PASSWORD`, and run `python scripts/init_db.py`.
4. Set `ADMIN_PASSWORD` (or create an admin with `python scripts/create_admin.py`), then set `AUTO_CREATE_ADMIN=false`.
5. Set `GEMINI_API_KEY` and configure SMTP (`MAIL_SERVER`, etc.). Consider setting `ALLOW_LOCAL_AI_FALLBACK=false` if you want strict Gemini-only grading/generation.
6. Serve **HTTPS** (via Nginx/Caddy reverse proxy or a cloud load balancer) and keep `SESSION_COOKIE_SECURE=true`.
   - **Running behind a reverse proxy?** By default the app reads `request.remote_addr` directly (ignoring client-supplied forwarding headers, which protects rate limiting from spoofing). Behind Nginx/Caddy, all users would share the proxy's IP unless you enable Werkzeug's `ProxyFix` with the exact number of trusted proxy hops — this also makes `request.is_secure` and HTTPS HSTS headers work when TLS terminates at the proxy. Wrap `app` in `wsgi.py` **only when directly behind a trusted proxy**:
     ```python
     from werkzeug.middleware.proxy_fix import ProxyFix
     app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
     ```
     And in Nginx pass `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`, `proxy_set_header X-Forwarded-Proto $scheme;`, and `proxy_set_header Host $host;`.
7. Restrict write permissions on `instance/uploads` to the application user; never expose `instance/` as a static web directory.

### Running with Waitress (Windows Server / cross-platform)

Waitress is already in `requirements.txt` (runs natively on Windows, unlike Gunicorn):

```powershell
$env:FLASK_ENV = "production"
.\.venv\Scripts\waitress-serve.exe --host 0.0.0.0 --port 8000 --threads 8 wsgi:app
```

Or run `python wsgi.py` (listens on `0.0.0.0:8000` with 8 threads).

To run as a background Windows Service, wrap the command with [NSSM](https://nssm.cc/) or Task Scheduler (`Program: C:\...\StudyMate\.venv\Scripts\python.exe`, `Arguments: wsgi.py`, `Start in: C:\...\StudyMate`, environment `FLASK_ENV=production`).

### Running with Gunicorn (Linux)

Gunicorn is included in `requirements.txt` for non-Windows platforms:

```bash
export FLASK_ENV=production
gunicorn --workers 3 --threads 4 --bind 0.0.0.0:8000 --timeout 120 wsgi:app
```

Example systemd service (`/etc/systemd/system/studymate.service`):

```ini
[Unit]
Description=StudyMate Flask App
After=network.target mysql.service

[Service]
User=www-data
WorkingDirectory=/srv/studymate
Environment="FLASK_ENV=production"
ExecStart=/srv/studymate/.venv/bin/gunicorn --workers 3 --threads 4 --bind 127.0.0.1:8000 --timeout 120 wsgi:app
Restart=always

[Install]
WantedBy=multi-user.target
```

Put Nginx in front of Gunicorn proxying to `127.0.0.1:8000` with TLS (`client_max_body_size` ≥ `MAX_UPLOAD_MB`, e.g. `20m`) and caching `/static/` assets directly.

### Updating & maintenance

- Non-destructive schema update: `python scripts/init_db.py`
- Full DB reset (destructive!): `python scripts/init_db.py --reset`
- Database backup: `mysqldump -u root -p studymate_db > backup.sql` (also back up `instance/uploads/` for PDFs and avatars).

---

## Verification Scope & Known Limitations

Transparency about what was verified in this development environment:

- **Verified fully offline / locally**:
  - All **49 Pytest tests pass** on MySQL/MariaDB (`studymate_test_db`), covering every module, cross-user isolation, role separation, CSRF, rate limits, OTP hashing/expiry/lockout, upload validation, quiz integrity, and security headers.
  - Full **real-browser Playwright E2E suite** passed in Google Chrome against a live Waitress server on `studymate_db` (registration, uploads, chat, notes/downloads, questions/convert-to-quiz, quiz timer & auto-submit, planner, progress, profile/avatar, settings, cross-user 404s, live admin suspension kick, announcements, mobile responsiveness, zero JS errors, and zero missing static assets — including offline Bootstrap Icons fonts).
  - PDF exports (`fpdf2`), Markdown sanitization (`bleach`), PyPDF page extraction, Pillow avatar verification, and session security were tested with real files and real DB writes.
- **Gemini API calls**: No live `GEMINI_API_KEY` was available in this build environment, so **live calls to Google's Gemini servers were not executed here**. The Gemini integration code (`app/services/ai_service.py`) uses the official `google-genai` SDK (`client.models.generate_content` with `response_mime_type="application/json"`), validated JSON parsing, and page-citation mapping; it was tested via **mocked Gemini responses** (schema & citation handling) and through the real local extractive fallback. Add your own `GEMINI_API_KEY` to `.env` to use live Gemini.
- **SMTP email delivery**: No live SMTP credentials were configured here, so **real email delivery to external inboxes was not executed**. OTP generation, HMAC storage, expiry, attempt lockout, dev-banner display, reset-token flow, and session invalidation were tested end-to-end; SMTP sending (`app/services/mail_service.py`) uses Python's standard `smtplib` with TLS/SSL and raises/logs cleanly on connection failure. Configure `MAIL_SERVER` to enable live emails.
- **Browser PDF viewer**: Inline preview embeds the PDF stream URL in an `<iframe>`/viewer container, which renders natively in Chrome, Edge, and Firefox (mobile browsers with limited inline PDF support can use the Download button).
- **Scanned PDFs**: Only PDFs with an embedded text layer are supported (PyPDF text extraction). Image-only scanned PDFs without OCR text are rejected at upload with a clear explanation (no OCR engine is bundled).
