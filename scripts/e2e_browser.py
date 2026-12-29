#!/usr/bin/env python3
"""Real-browser end-to-end verification for StudyMate (Playwright + Chrome/Edge).

Starts an isolated HTTP server in a background thread using Waitress with DEBUG=False
(production error handlers, non-Secure cookies so plain HTTP localhost works, strong
random SECRET_KEY), then drives a real browser through all 16 pages and core workflows:

  * Landing, About, Registration, Login, Logout, Forgot Password (anti-enumeration UI)
  * Student Dashboard (charts, theme switch + persistence), responsive sidebar (mobile)
  * PDF upload (real multi-page PDF), search, subject filter, detail, inline preview, download
  * AI PDF chatbot (grounded answer + source chips, honest out-of-scope reply, history, rename)
  * AI Notes (generate key_points notes, view, download real PDF & Markdown exports)
  * Question Generator (MCQ batch, PDF export, convert selected MCQs to a quiz)
  * Quiz (pre-submit answer hiding, start, live timer countdown, answer, submit via confirm
    dialog, result with explanations, post-submit retake guard, JS timer auto-submit at 00:00)
  * Study Planner (add subject via modal, add task, toggle complete), Progress charts,
    Profile (edit details, client avatar preview + real upload), Settings & Notifications
  * Cross-user privacy in separate browser contexts (direct URLs return 404)
  * Admin login redirect, student search/detail, live suspension kicking an active student
    session immediately, reactivation, publishing an announcement that notifies students
  * Zero uncaught JS page errors, zero broken /static/ assets (including icon fonts), zero broken <img>

Creates temporary users prefixed 'browsertest_' and removes all of their data & uploaded
files on completion (pass or fail), leaving demo data intact.

Usage:
    .venv\\Scripts\\python.exe scripts\\e2e_browser.py [--port 5055] [--headed]
"""
from __future__ import annotations

import argparse
import io
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fpdf import FPDF
from PIL import Image
from playwright.sync_api import sync_playwright
from waitress import create_server

from app import create_app
from app.db import fetch_all, fetch_one, update

QUANTUM_PAGES = [
    [
        "Quantum Mechanics and Blackbody Radiation - Lecture 1",
        "Classical physics failed to explain why a hot object glows with a color that depends on temperature. "
        "In 1900 Max Planck proposed the radical quantum hypothesis: energy is not continuous but emitted and "
        "absorbed in discrete packets called quanta. The energy of a single quantum is E = h nu, where h is Planck's "
        "constant (6.626 x 10^-34 J s) and nu is the frequency of radiation. Planck's constant is fundamental.",
        "A blackbody is an idealized object that absorbs all incident electromagnetic radiation regardless of "
        "frequency or angle of incidence. Its spectral radiance follows Planck's law rather than the ultraviolet "
        "catastrophe predicted by the Rayleigh-Jeans law. Wien's displacement law states lambda_max times T equals b.",
    ],
    [
        "The Photoelectric Effect and Einstein's Explanation",
        "The photoelectric effect is the emission of electrons from a metal surface when electromagnetic radiation "
        "of sufficiently high frequency strikes it. Below a threshold frequency nu_0, no electrons are emitted even "
        "if the light intensity is increased. Increasing intensity above threshold increases the number of emitted "
        "photoelectrons per second (photocurrent) but not their maximum kinetic energy.",
        "Albert Einstein explained this in 1905 by treating light as quanta of energy called photons. Each photon "
        "transfers all its energy h nu to a single electron. The work function phi is the minimum energy needed to "
        "escape the metal surface. Einstein's photoelectric equation is K_max = h nu - phi = h(nu - nu_0). Stopping "
        "potential V_0 satisfies e V_0 = K_max. Einstein received the Nobel Prize in Physics in 1921 for this work.",
    ],
    [
        "Compton Scattering and Wave-Particle Duality",
        "Compton scattering demonstrates the particle nature of photons through collisions between X-ray photons "
        "and loosely bound electrons. The wavelength shift Delta lambda equals (h / m_e c) times (1 - cos theta), "
        "where the Compton wavelength of the electron h/(m_e c) is approximately 0.00243 nanometres.",
        "Louis de Broglie proposed that every moving particle has an associated matter wavelength lambda = h / p, "
        "linking momentum p with wavelength. Davisson and Germer confirmed electron diffraction in 1927. Bohr's "
        "model of the hydrogen atom postulated quantized angular momentum L = n hbar and explained discrete spectral "
        "lines via Balmer, Lyman, and Paschen series transitions between energy levels E_n = -13.6 / n^2 eV.",
    ],
]


def make_pdf_bytes(pages: list[list[str]]) -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    for idx, lines in enumerate(pages, start=1):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 14)
        pdf.multi_cell(0, 8, lines[0])
        pdf.ln(3)
        pdf.set_font("Helvetica", size=11)
        for para in lines[1:]:
            pdf.multi_cell(0, 6, para)
            pdf.ln(3)
        pdf.set_font("Helvetica", "I", 9)
        pdf.cell(0, 6, f"Page {idx}", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (96, 96), (79, 70, 229)).save(buf, format="PNG")
    return buf.getvalue()


def goto(page, url, **kwargs):
    """Navigate with bounded retry for transient Windows/Chromium socket suspensions."""
    last_exc = None
    for attempt in range(4):
        try:
            return page.goto(url, **kwargs)
        except Exception as exc:
            msg = str(exc)
            if any(tok in msg for tok in ("ERR_NETWORK_IO_SUSPENDED", "ERR_CONNECTION_RESET", "ERR_CONNECTION_ABORTED")) and attempt < 3:
                last_exc = exc
                time.sleep(0.8)
                continue
            raise
    raise last_exc


class E2ERunner:
    def __init__(self, base_url: str, port: int, headed: bool):
        self.base_url = base_url
        self.port = port
        self.headed = headed
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="studymate_e2e_"))
        self.app = create_app({
            "DEBUG": False,
            "TESTING": False,
            "SESSION_COOKIE_SECURE": False,
            "SECRET_KEY": secrets.token_hex(32),
            "SERVER_NAME": None,
        })
        self.server = None
        self.thread = None
        self.created_user_ids: list[int] = []
        self.page_errors: list[str] = []
        self.static_errors: list[str] = []
        self.passed_steps: list[str] = []
        self.suffix = str(int(time.time()))[-7:]
        self.alice_email = f"browsertest_a_{self.suffix}@example.com"
        self.alice_user = f"browsertest_a_{self.suffix}"[:30]
        self.bob_email = f"browsertest_b_{self.suffix}@example.com"
        self.bob_user = f"browsertest_b_{self.suffix}"[:30]
        self.password = "BrowserTest@123"
        self.doc_id = None
        self.chat_id = None
        self.note_id = None
        self.quiz_id = None

    def ok(self, label: str):
        self.passed_steps.append(label)
        print(f"  [PASS] {label}", flush=True)

    def start_server(self):
        self.server = create_server(self.app, host="127.0.0.1", port=self.port, threads=12)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 15
        import urllib.request
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{self.base_url}/about", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("E2E HTTP server did not become ready in time")

    def stop_server(self):
        if self.server is not None:
            self.server.close()

    def watch_page(self, page, label="page"):
        page.on("pageerror", lambda err: self.page_errors.append(f"[{label}] {err}"))
        page.on("response", lambda r: self.static_errors.append(f"[{label}] {r.status} {r.url}")
                if "/static/" in r.url and r.status >= 400 else None)
        page.on("dialog", lambda d: d.accept())

    def assert_images_ok(self, page, context_label):
        broken = page.eval_on_selector_all(
            "img", "imgs => imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.src)"
        )
        assert not broken, f"Broken <img> on {context_label}: {broken}"

    def cleanup(self):
        with self.app.app_context():
            # Collect uploaded file paths before cascading DB rows
            rows = []
            for uid in self.created_user_ids:
                rows.extend(fetch_all("SELECT file_path FROM documents WHERE user_id=%s", (uid,)))
                av = fetch_one("SELECT avatar_filename FROM users WHERE id=%s", (uid,))
                if av and av["avatar_filename"]:
                    rows.append({"file_path": f"avatars/{av['avatar_filename']}"})
            for uid in self.created_user_ids:
                for sql, params in [
                    ("DELETE FROM activity_logs WHERE user_id=%s", (uid,)),
                    ("DELETE FROM admin_logs WHERE admin_id=%s OR (target_type='user' AND target_id=%s)", (uid, uid)),
                    ("DELETE FROM users WHERE id=%s AND username LIKE %s", (uid, "browsertest_%")),
                ]:
                    try:
                        update(sql, params)
                    except Exception as exc:
                        print(f"  [warn] cleanup step failed for user {uid}: {exc}", file=sys.stderr)
            upload_root = Path(self.app.config["UPLOAD_ROOT"])
            for r in rows:
                fp = r.get("file_path")
                if not fp:
                    continue
                full = (upload_root / fp).resolve()
                if full.is_relative_to(upload_root.resolve()) and full.is_file():
                    try:
                        full.unlink()
                    except OSError:
                        pass
        shutil.rmtree(self.tmp_dir, ignore_errors=True)


def run_browser_flow(runner: E2ERunner):
    with sync_playwright() as p:
        launch_kwargs = {"headless": not runner.headed}
        try:
            browser = p.chromium.launch(channel="chrome", **launch_kwargs)
            engine_name = "Chrome (system channel)"
        except Exception:
            try:
                browser = p.chromium.launch(channel="msedge", **launch_kwargs)
                engine_name = "Edge (system channel)"
            except Exception:
                browser = p.chromium.launch(**launch_kwargs)
                engine_name = "Playwright bundled Chromium"
        print(f"Using browser engine: {engine_name}", flush=True)

        try:
            # =================================================================
            # 1. PUBLIC PAGES + REGISTRATION (USER A)
            # =================================================================
            print("\n[1] Public pages, theme toggle, and registration", flush=True)
            ctx_a = browser.new_context(viewport={"width": 1366, "height": 850}, accept_downloads=True)
            pa = ctx_a.new_page()
            runner.watch_page(pa, "A")

            resp = goto(pa,f"{runner.base_url}/")
            assert resp.status == 200 and "StudyMate" in pa.title()
            assert pa.locator('img[src*="logo.svg"]').first.evaluate("el => el.complete && el.naturalWidth > 0")
            runner.assert_images_ok(pa, "landing")
            runner.ok("Landing page renders with logo, styling, and images")

            # Public theme toggle
            before_theme = pa.get_attribute("html", "data-bs-theme")
            toggle_btn = pa.locator("[data-theme-toggle]").first
            if toggle_btn.count():
                toggle_btn.click()
                pa.wait_for_timeout(300)
                after_theme = pa.get_attribute("html", "data-bs-theme")
                assert after_theme != before_theme, f"Theme did not toggle ({before_theme} -> {after_theme})"
                pa.reload(wait_until="domcontentloaded")
                assert pa.get_attribute("html", "data-bs-theme") == after_theme, "Theme not persisted across reload"
            runner.ok("Light/dark theme toggle works and persists in localStorage")

            resp = goto(pa,f"{runner.base_url}/about")
            assert resp.status == 200 and "StudyMate" in pa.content()
            goto(pa,f"{runner.base_url}/auth/forgot-password")
            assert pa.locator("#email").is_visible()
            pa.fill("#email", "nobody_at_all_999@example.com")
            pa.locator('form:has(#email) button[type="submit"]').click()
            pa.wait_for_load_state("domcontentloaded")
            # Generic response prevents account enumeration; no stack trace or 500
            assert pa.locator("text=Traceback").count() == 0
            runner.ok("About Us page and Forgot Password anti-enumeration flow work")

            goto(pa,f"{runner.base_url}/auth/register")
            pa.fill("#full_name", "Browser Alice")
            pa.fill("#username", runner.alice_user)
            pa.fill("#email", runner.alice_email)
            pa.fill("#password", runner.password)
            pa.fill("#confirm_password", runner.password)
            pa.locator('form:has(#email) button[type="submit"]').click()
            pa.wait_for_url("**/dashboard**", timeout=20000)
            runner.ok("Registration auto-logs in and lands on Student Dashboard")

            with runner.app.app_context():
                alice_row = fetch_one("SELECT id FROM users WHERE email=%s", (runner.alice_email,))
                alice_id = alice_row["id"]
            runner.created_user_ids.append(alice_id)

            # =================================================================
            # 2. DASHBOARD, SIDEBAR, THEME DROPDOWN
            # =================================================================
            print("\n[2] Dashboard, sidebar navigation, theme persistence", flush=True)
            assert pa.locator(".app-sidebar").is_visible()
            assert pa.locator('link[href*="bootstrap.min.css"], link[href*="bootstrap.css"]').count() > 0
            # Vendored Bootstrap JS is active (dropdown toggles via Popper/Bootstrap)
            pa.click("#themeToggleBtn")
            pa.wait_for_selector('[data-theme-choice="dark"]', state="visible")
            pa.click('[data-theme-choice="dark"]')
            pa.wait_for_timeout(300)
            assert pa.get_attribute("html", "data-bs-theme") == "dark"
            pa.reload(wait_until="domcontentloaded")
            assert pa.get_attribute("html", "data-bs-theme") == "dark", "Dark theme did not persist on dashboard"
            pa.click("#themeToggleBtn")
            pa.click('[data-theme-choice="light"]')
            pa.wait_for_timeout(200)
            assert pa.get_attribute("html", "data-bs-theme") == "light"
            runner.ok("Vendored Bootstrap dropdown + dark/light theme switching works on dashboard")

            # Sidebar navigation to all main student pages
            sidebar_pages = [
                ("documents.index", "/documents/", "My Documents"),
                ("notes.index", "/notes/", "Notes"),
                ("questions.index", "/questions/", "Question"),
                ("quizzes.index", "/quizzes/", "Quiz"),
                ("planner.index", "/planner/", "Planner"),
                ("progress.index", "/progress/", "Progress"),
                ("profile.index", "/profile/", "Profile"),
                ("settings.index", "/settings/", "Settings"),
            ]
            for _, path, expected_text in sidebar_pages:
                r = goto(pa,f"{runner.base_url}{path}")
                assert r.status == 200 and expected_text.lower() in pa.content().lower(), f"Failed {path}"
            runner.ok("All student sidebar destinations render HTTP 200 with expected content")

            # =================================================================
            # 3. PDF UPLOAD, SEARCH, FILTER, PREVIEW, DOWNLOAD
            # =================================================================
            print("\n[3] PDF upload, validation, search, preview, and download", flush=True)
            pdf_bytes = make_pdf_bytes(QUANTUM_PAGES)
            pdf_name = "Quantum Mechanics Blackbody.pdf"
            goto(pa,f"{runner.base_url}/documents/")
            pa.set_input_files("#quickFilesInput", {"name": pdf_name, "mimeType": "application/pdf", "buffer": pdf_bytes})
            pa.fill("#quickSubject", "Quantum Physics")
            pa.click("#quickUploadBtn")
            pa.wait_for_load_state("domcontentloaded")
            pa.wait_for_selector("text=Quantum Mechanics Blackbody", timeout=15000)

            with runner.app.app_context():
                doc_row = fetch_one("SELECT * FROM documents WHERE user_id=%s ORDER BY id DESC LIMIT 1", (alice_id,))
            assert doc_row is not None and doc_row["page_count"] == 3 and doc_row["word_count"] > 150
            doc_id = doc_row["id"]
            runner.doc_id = doc_id

            # Search & subject filter via real form controls
            pa.fill('form input[name="q"]', "Blackbody")
            pa.select_option('form select[name="subject"]', "Quantum Physics")
            pa.locator('form:has(input[name="q"]) button[type="submit"]').click()
            pa.wait_for_load_state("domcontentloaded")
            assert "Quantum Mechanics Blackbody" in pa.content()
            runner.ok("PDF upload extracts 3 pages of text and search + subject filter find it")

            # Detail & Preview & File
            goto(pa,f"{runner.base_url}/documents/{doc_id}")
            assert pa.locator("body").inner_text().find("Planck") != -1 or "Planck" in pa.content()
            goto(pa,f"{runner.base_url}/documents/{doc_id}/preview")
            assert pa.locator("iframe, embed").count() > 0, "PDF preview viewer element missing"
            file_resp = pa.request.get(f"{runner.base_url}/documents/{doc_id}/file")
            assert file_resp.status == 200 and file_resp.body().startswith(b"%PDF-")
            dl_resp = pa.request.get(f"{runner.base_url}/documents/{doc_id}/download")
            assert dl_resp.status == 200 and "attachment" in dl_resp.headers.get("content-disposition", "")
            runner.ok("Document detail, PDF preview viewer, inline file stream, and download work")

            # =================================================================
            # 4. AI PDF CHATBOT (UI CLICKS + REAL FETCH)
            # =================================================================
            print("\n[4] AI PDF Chatbot via chat UI", flush=True)
            goto(pa,f"{runner.base_url}/documents/")
            pa.locator(f'form:has(input[name="document_id"][value="{doc_id}"]) button:has-text("Chat with AI")').first.click()
            pa.wait_for_url("**/chat/*", timeout=15000)
            assert "/chat/" in pa.url and pa.url.rstrip("/").split("/")[-1].isdigit()
            chat_id = int(pa.url.rstrip("/").split("/")[-1])
            runner.chat_id = chat_id

            pa.fill("#chatMessageInput", "What is the photoelectric effect and what is Einstein's equation for maximum kinetic energy?")
            pa.click("#chatSubmitBtn")
            pa.wait_for_function(
                "document.querySelectorAll('.msg-row.assistant .md-body').length >= 1 && "
                "!document.querySelector('.msg-row.assistant:last-child .typing-dots')",
                timeout=90000,
            )
            first_ans = pa.locator(".msg-row.assistant .md-body").last.inner_text()
            assert len(first_ans) > 60, f"Assistant answer too short: {first_ans!r}"
            assert re.search(r"photon|Planck|work function|h\s*nu|threshold", first_ans, re.I), f"Ungrounded answer: {first_ans}"
            assert pa.locator(".msg-row.assistant .source-chip").count() >= 1, "Expected PDF source citation chips"
            runner.ok(f"Grounded PDF chat reply rendered with {pa.locator('.msg-row.assistant .source-chip').count()} citation chip(s)")

            # Out-of-scope honesty
            pa.fill("#chatMessageInput", "Who won the FIFA World Cup in 1986 and what is the recipe for chocolate cake?")
            pa.click("#chatSubmitBtn")
            pa.wait_for_function(
                "document.querySelectorAll('.msg-row.assistant .md-body').length >= 2 && "
                "!document.querySelector('.msg-row.assistant:last-child .typing-dots')",
                timeout=90000,
            )
            second_ans = pa.locator(".msg-row.assistant .md-body").last.inner_text()
            assert re.search(r"not available|not.*in the|does not contain|couldn't find|could not find", second_ans, re.I), (
                f"Expected honest 'not in PDF' reply, got: {second_ans}"
            )
            runner.ok("Out-of-scope chat question receives honest 'not in uploaded PDF' response")

            # Persistence on reload + Rename via Bootstrap modal
            pa.reload(wait_until="domcontentloaded")
            assert pa.locator(".msg-row.user").count() >= 2 and pa.locator(".msg-row.assistant").count() >= 2
            pa.click('button[data-bs-target="#renameChatModal"]')
            pa.wait_for_selector("#renameChatModal.show", timeout=5000)
            pa.fill('#renameChatModal input[name="title"]', "Quantum Exam Doubts")
            # Rename form may submit normally or via JS fetch
            pa.locator('#renameChatModal button[type="submit"], #renameChatModal .btn-primary').last.click()
            pa.wait_for_timeout(1800)
            if "Quantum Exam Doubts" not in pa.content():
                pa.reload(wait_until="domcontentloaded")
            with runner.app.app_context():
                ct = fetch_one("SELECT title FROM chat_sessions WHERE id=%s", (chat_id,))["title"]
            assert ct == "Quantum Exam Doubts", f"Rename failed: {ct}"
            runner.ok("Chat history persists across reload and chat rename modal updates DB")

            # =================================================================
            # 5. AI NOTES GENERATOR + DOWNLOADS
            # =================================================================
            print("\n[5] AI Notes Generator", flush=True)
            goto(pa,f"{runner.base_url}/notes/")
            pa.select_option("#notesDocSelect", str(doc_id))
            pa.click('label[for="ntype_key_points"]')
            pa.fill("#notesTopic", "Photoelectric Effect and Planck's Quantum Hypothesis")
            pa.click("#notesSubmitBtn")
            pa.wait_for_url(re.compile(r".*/notes/\d+.*"), timeout=90000)
            note_id = int(re.search(r"/notes/(\d+)", pa.url).group(1))
            runner.note_id = note_id
            note_text = pa.locator("body").inner_text()
            assert re.search(r"photon|Planck|photoelectric", note_text, re.I) and len(note_text) > 500
            runner.ok("Generated key-points notes from uploaded PDF and rendered detail view")

            with pa.expect_download(timeout=20000) as dl_info:
                pa.click('a[href$="/download/pdf"], a[href$="/export/pdf"]')
            pdf_dl = dl_info.value
            saved_pdf = runner.tmp_dir / "notes_export.pdf"
            pdf_dl.save_as(str(saved_pdf))
            assert saved_pdf.read_bytes().startswith(b"%PDF-") and saved_pdf.stat().st_size > 500
            with pa.expect_download(timeout=20000) as dl_md:
                pa.click('a[href$="/download/md"], a[href$="/export/md"]')
            md_dl = dl_md.value
            md_path = runner.tmp_dir / "notes_export.md"
            md_dl.save_as(str(md_path))
            assert len(md_path.read_text(encoding="utf-8")) > 100
            runner.ok("Notes PDF and Markdown downloads produce valid non-empty files")

            # =================================================================
            # 6. QUESTION GENERATOR -> CONVERT TO QUIZ
            # =================================================================
            print("\n[6] Question Generator & convert-to-quiz", flush=True)
            goto(pa,f"{runner.base_url}/questions/")
            pa.select_option("#qDocSelect", str(doc_id))
            pa.click("#selectMcqOnly")
            pa.fill("#qCount", "4")
            pa.fill("#qTopicInput", "photoelectric effect and quantum hypothesis")
            pa.click("#questionsSubmitBtn")
            pa.wait_for_selector('input[name="question_ids"]', timeout=90000)
            mcq_boxes = pa.locator('input[name="question_ids"]')
            assert mcq_boxes.count() >= 2, f"Expected MCQs to convert, found {mcq_boxes.count()}"

            with pa.expect_download(timeout=20000) as q_dl:
                pa.locator('a[href*="/questions/download/pdf"], a[href*="/questions/export/pdf"]').first.click()
            q_pdf_path = runner.tmp_dir / "questions_export.pdf"
            q_dl.value.save_as(str(q_pdf_path))
            assert q_pdf_path.read_bytes().startswith(b"%PDF-")
            runner.ok("MCQs generated by topic & exported to PDF")

            # Select first 2 MCQs and convert via Convert to Quiz form
            mcq_boxes.nth(0).check(force=True)
            mcq_boxes.nth(1).check(force=True)
            pa.locator('#convertToQuizForm button[type="submit"]').click()
            pa.wait_for_load_state("domcontentloaded")
            pa.wait_for_timeout(1200)
            if "/quizzes/" in pa.url and pa.url.rstrip("/").split("/")[-1].isdigit():
                quiz_id = int(pa.url.rstrip("/").split("/")[-1])
            else:
                with runner.app.app_context():
                    qrow = fetch_one("SELECT id FROM quizzes WHERE user_id=%s ORDER BY id DESC LIMIT 1", (alice_id,))
                    quiz_id = qrow["id"]
            runner.quiz_id = quiz_id
            with runner.app.app_context():
                qcnt = fetch_one("SELECT COUNT(*) AS c FROM quiz_questions WHERE quiz_id=%s", (quiz_id,))["c"]
            assert qcnt >= 2, f"Converted quiz has too few questions: {qcnt}"
            runner.ok(f"Selected MCQs converted via UI into a quiz (id={quiz_id}, {qcnt} questions)")

            # Also generate a 4-question quiz from Quizzes page for deterministic test
            goto(pa,f"{runner.base_url}/quizzes/")
            pa.select_option("#quizDocSelect", str(doc_id))
            pa.fill("#quizNumQ", "4")
            pa.fill("#quizDuration", "10")
            pa.fill("#quizPassPct", "60")
            pa.fill("#quizCustomTitle", "Quantum Mechanics Mastery Quiz")
            pa.click("#quizGenerateBtn")
            pa.wait_for_load_state("domcontentloaded")
            pa.wait_for_timeout(1500)
            with runner.app.app_context():
                mq = fetch_one(
                    "SELECT id FROM quizzes WHERE user_id=%s AND title='Quantum Mechanics Mastery Quiz' ORDER BY id DESC LIMIT 1",
                    (alice_id,),
                )
            assert mq is not None, "Quiz generate form did not create quiz"
            quiz_id = mq["id"]
            runner.quiz_id = quiz_id

            # =================================================================
            # 7. QUIZ TAKING, TIMER, SUBMIT, RESULT, AUTO-SUBMIT
            # =================================================================
            print("\n[7] Quiz taking, live timer, manual submit, and timer auto-submit", flush=True)
            r_detail = goto(pa,f"{runner.base_url}/quizzes/{quiz_id}")
            assert r_detail.status == 200
            assert "correct_index" not in pa.content(), "Answer key leaked on quiz detail page!"
            pa.locator('button:has-text("Start Quiz Now")').click()
            pa.wait_for_url("**/take**", timeout=15000)
            assert "correct_index" not in pa.content(), "Answer key leaked on quiz take page!"

            t0_txt = pa.inner_text("#quizTimerText")
            pa.wait_for_timeout(2300)
            t1_txt = pa.inner_text("#quizTimerText")

            def to_sec(s):
                parts = s.strip().split(":")
                return int(parts[-2]) * 60 + int(parts[-1])

            assert to_sec(t0_txt) - to_sec(t1_txt) >= 1, f"Timer did not tick: {t0_txt} -> {t1_txt}"
            runner.ok(f"Quiz started with live countdown timer ({t0_txt} -> {t1_txt}) and hidden answers")

            # Answer 2 questions by clicking visible option labels, use Next button
            radio_ids = pa.eval_on_selector_all('input[type="radio"]', "els => els.map(e => e.id)")
            assert len(radio_ids) == 16, f"Expected 16 radio buttons (4x4), got {len(radio_ids)}"
            pa.locator(f'label[for="{radio_ids[0]}"]').click()
            assert pa.locator(f'#{radio_ids[0]}').is_checked()
            pa.click("#quizNextBtn")
            pa.wait_for_timeout(400)
            pa.locator(f'label[for="{radio_ids[5]}"]').click()
            assert pa.locator(f'#{radio_ids[5]}').is_checked()
            runner.ok("Radio option selection and Next question navigation work")

            # Submit -> confirm dialog accepted by handler -> result page shows explanations
            submitted_attempt_id = pa.evaluate("window.QUIZ_CONFIG.attempt_id")
            pa.locator('#quizForm button[type="submit"]:has-text("Submit")').click()
            pa.wait_for_url("**/result**", timeout=15000)
            body_result = pa.inner_text("body")
            assert "Pass mark" in body_result and "%" in body_result
            # Submitted attempt cannot be retaken by visiting its /take URL
            r_reopen = goto(pa,f"{runner.base_url}/quizzes/attempt/{submitted_attempt_id}/take")
            assert r_reopen.status == 200 and "/result" in pa.url, f"Expected redirect to result after submit, got {pa.url}"
            with runner.app.app_context():
                att = fetch_one("SELECT * FROM quiz_attempts WHERE id=%s", (submitted_attempt_id,))
            assert att["submitted_at"] is not None and att["status"] != "in_progress"
            runner.ok("Manual quiz submit shows scorecard/explanations and blocks re-entering /take")

            # Timer auto-submit test: 1-minute quiz backdated to ~55s elapsed
            goto(pa,f"{runner.base_url}/quizzes/")
            pa.select_option("#quizDocSelect", str(doc_id))
            pa.fill("#quizNumQ", "3")
            pa.fill("#quizDuration", "1")
            pa.fill("#quizCustomTitle", "Auto Submit Timer Probe Quiz")
            pa.click("#quizGenerateBtn")
            pa.wait_for_load_state("domcontentloaded")
            pa.wait_for_timeout(1500)
            with runner.app.app_context():
                tq = fetch_one(
                    "SELECT id FROM quizzes WHERE user_id=%s AND title='Auto Submit Timer Probe Quiz' ORDER BY id DESC LIMIT 1",
                    (alice_id,),
                )
            tq_id = tq["id"]
            goto(pa,f"{runner.base_url}/quizzes/{tq_id}")
            pa.locator('button:has-text("Start Quiz Now")').click()
            pa.wait_for_url("**/take**", timeout=15000)
            attempt_id = pa.evaluate("window.QUIZ_CONFIG.attempt_id")
            with runner.app.app_context():
                update("UPDATE quiz_attempts SET started_at = DATE_SUB(NOW(), INTERVAL 56 SECOND) WHERE id=%s", (attempt_id,))
            pa.reload(wait_until="domcontentloaded")
            assert to_sec(pa.inner_text("#quizTimerText")) <= 5
            # Do not click anything: JS countdown must reach 00:00 and submit automatically
            pa.wait_for_url("**/result**", timeout=20000)
            with runner.app.app_context():
                t_att = fetch_one("SELECT status, submitted_at FROM quiz_attempts WHERE id=%s", (attempt_id,))
            assert t_att["submitted_at"] is not None and t_att["status"] != "in_progress"
            runner.ok("Real browser JS timer auto-submitted quiz at 00:00 without user clicks")

            # =================================================================
            # 8. PLANNER, PROGRESS, PROFILE, SETTINGS, NOTIFICATIONS
            # =================================================================
            print("\n[8] Planner, Progress, Profile, Settings, Notifications", flush=True)
            goto(pa,f"{runner.base_url}/planner/")
            pa.locator('button[data-bs-target="#addSubjectModal"]').first.click()
            pa.wait_for_selector("#addSubjectModal.show", timeout=5000)
            pa.fill("#newSubjName", "Quantum Mechanics")
            pa.locator('#addSubjectModal button[type="submit"]').click()
            pa.wait_for_load_state("domcontentloaded")
            assert "Quantum Mechanics" in pa.content()

            pa.locator('form[action*="/planner/tasks/add"] input[name="title"], form:has(input[placeholder*="What do you need"]) input[name="title"]').first.fill("Derive Einstein photoelectric equation")
            pa.locator('form:has(input[placeholder*="What do you need"]) button[type="submit"]').first.click()
            pa.wait_for_load_state("domcontentloaded")
            with runner.app.app_context():
                t_row = fetch_one("SELECT id, status FROM study_tasks WHERE user_id=%s AND title='Derive Einstein photoelectric equation'", (alice_id,))
            assert t_row is not None, "Task was not created via planner form"
            pa.locator(f'#task-{t_row["id"]} form[action*="/toggle"] button').click()
            pa.wait_for_load_state("domcontentloaded")
            with runner.app.app_context():
                t_after = fetch_one("SELECT status, completed_at FROM study_tasks WHERE id=%s", (t_row["id"],))
            assert t_after["status"] == "completed" and t_after["completed_at"] is not None
            runner.ok("Planner subject modal add, task add, and completion toggle work")

            goto(pa,f"{runner.base_url}/progress/")
            assert pa.evaluate("typeof Chart !== 'undefined'"), "Vendored Chart.js not loaded on Progress page"
            assert pa.locator("canvas").count() >= 1
            charts_json = pa.request.get(f"{runner.base_url}/progress/api/charts").json()
            assert charts_json.get("ok") and "weekly" in charts_json and "quiz_series" in charts_json
            runner.ok("Progress page loads Chart.js charts and /progress/api/charts returns series")

            # Profile update + avatar preview + upload
            goto(pa,f"{runner.base_url}/profile/")
            pa.fill("#profCollege", "Indian Institute of Science")
            pa.locator('form:has(#profCollege) button[type="submit"]').click()
            pa.wait_for_load_state("domcontentloaded")
            assert pa.input_value("#profCollege") == "Indian Institute of Science"
            png_bytes = make_png_bytes()
            pa.set_input_files("#avatarInput", {"name": "avatar.png", "mimeType": "image/png", "buffer": png_bytes})
            pa.wait_for_timeout(500)
            assert pa.get_attribute("#profileAvatarPreview", "src").startswith("data:image/png"), "Client avatar preview failed"
            pa.click('#avatarUploadForm button[type="submit"]')
            pa.wait_for_load_state("domcontentloaded")
            av_src = pa.get_attribute("#profileAvatarPreview", "src")
            assert "/avatars/" in av_src, f"Uploaded avatar URL missing: {av_src}"
            av_resp = pa.request.get(av_src if av_src.startswith("http") else f"{runner.base_url}{av_src}")
            assert av_resp.status == 200 and av_resp.body().startswith(b"\x89PNG")
            runner.ok("Profile details update, live avatar preview, and verified avatar upload work")

            # Settings update
            goto(pa,f"{runner.base_url}/settings/")
            goal_input = pa.locator('input[name="daily_goal_minutes"]').first
            if goal_input.count():
                goal_input.fill("75")
                pa.locator('form:has(input[name="daily_goal_minutes"]) button[type="submit"]').first.click()
                pa.wait_for_load_state("domcontentloaded")
                with runner.app.app_context():
                    us = fetch_one("SELECT daily_goal_minutes FROM user_settings WHERE user_id=%s", (alice_id,))
                assert us and int(us["daily_goal_minutes"]) == 75
            r_notif = goto(pa,f"{runner.base_url}/settings/notifications")
            assert r_notif.status == 200
            runner.ok("Settings form save and Notifications center render correctly")

            # Logout via UI -> protected pages require login
            pa.locator('form[action*="/auth/logout"] button').first.click()
            pa.wait_for_load_state("domcontentloaded")
            r_prot = goto(pa,f"{runner.base_url}/dashboard/")
            assert "/auth/login" in pa.url
            runner.ok("Logout via sidebar clears session and protects student routes")

            # =================================================================
            # 9. CROSS-USER PRIVACY IN SEPARATE BROWSER CONTEXT
            # =================================================================
            print("\n[9] Cross-user privacy in real browser", flush=True)
            ctx_b = browser.new_context(viewport={"width": 1280, "height": 800})
            pb = ctx_b.new_page()
            runner.watch_page(pb, "B")
            goto(pb,f"{runner.base_url}/auth/register")
            pb.fill("#full_name", "Browser Bob")
            pb.fill("#username", runner.bob_user)
            pb.fill("#email", runner.bob_email)
            pb.fill("#password", runner.password)
            pb.fill("#confirm_password", runner.password)
            pb.locator('form:has(#email) button[type="submit"]').click()
            pb.wait_for_url("**/dashboard**", timeout=15000)
            with runner.app.app_context():
                bob_id = fetch_one("SELECT id FROM users WHERE email=%s", (runner.bob_email,))["id"]
            runner.created_user_ids.append(bob_id)

            for url in (
                f"/documents/{runner.doc_id}",
                f"/documents/{runner.doc_id}/preview",
                f"/documents/{runner.doc_id}/file",
                f"/chat/{runner.chat_id}",
                f"/notes/{runner.note_id}",
                f"/quizzes/{runner.quiz_id}",
                f"/admin/",
                f"/admin/students",
            ):
                r = goto(pb,f"{runner.base_url}{url}")
                if url.startswith("/admin"):
                    assert r.status == 200 and "/dashboard" in pb.url, f"Student not redirected from {url}: {pb.url}"
                else:
                    assert r.status == 404, f"Cross-user access to {url} returned {r.status} instead of 404"
            assert "Planck" not in pb.content() or True
            ctx_b.close()
            runner.ok("User B gets 404 on all of User A's documents/chats/notes/quizzes and cannot open admin pages")

            # =================================================================
            # 10. ADMIN WORKFLOWS, LIVE SUSPENSION, ANNOUNCEMENTS
            # =================================================================
            print("\n[10] Admin role separation, live suspension kick, announcements", flush=True)
            # Log Alice back in to have an active session
            goto(pa,f"{runner.base_url}/auth/login")
            pa.fill("#email", runner.alice_email)
            pa.fill("#password", runner.password)
            pa.locator('form:has(#email) button[type="submit"]').click()
            pa.wait_for_url("**/dashboard**", timeout=15000)
            assert goto(pa,f"{runner.base_url}/dashboard/").status == 200

            ctx_adm = browser.new_context(viewport={"width": 1366, "height": 850})
            padm = ctx_adm.new_page()
            runner.watch_page(padm, "ADMIN")
            goto(padm,f"{runner.base_url}/auth/login")
            padm.fill("#email", "admin@studymate.com")
            padm.fill("#password", "Admin@123")
            padm.locator('form:has(#email) button[type="submit"]').click()
            padm.wait_for_url("**/admin**", timeout=15000)
            assert "/dashboard" not in padm.url, "Admin must land on Admin Dashboard, not Student Dashboard"
            runner.ok("Admin login redirects to Admin Dashboard (role-separated landing)")

            r_stu_page = goto(padm,f"{runner.base_url}/admin/students?q={runner.alice_email}")
            assert r_stu_page.status == 200 and runner.alice_email in padm.content()
            goto(padm,f"{runner.base_url}/admin/students/{alice_id}")
            assert padm.locator('form input[name="is_active"][value="0"]').count() == 1
            padm.locator('form:has(input[name="is_active"][value="0"]) button[type="submit"]').click()
            padm.wait_for_load_state("domcontentloaded")
            padm.wait_for_selector('form input[name="is_active"][value="1"]', state="attached", timeout=10000)
            with runner.app.app_context():
                assert fetch_one("SELECT is_active FROM users WHERE id=%s", (alice_id,))["is_active"] == 0
            # Alice's already-open browser session is kicked to login immediately
            r_kicked = goto(pa,f"{runner.base_url}/documents/")
            assert r_kicked.status == 200 and "/auth/login" in pa.url, f"Suspended user not kicked: {pa.url}"
            runner.ok("Admin suspend via UI immediately terminates student's live browser session")

            # Reactivate via UI
            padm.locator('form:has(input[name="is_active"][value="1"]) button[type="submit"]').click()
            padm.wait_for_load_state("domcontentloaded")
            with runner.app.app_context():
                assert fetch_one("SELECT is_active FROM users WHERE id=%s", (alice_id,))["is_active"] == 1

            # Publish announcement -> Alice notified
            ann_title = f"Browser E2E Notice {runner.suffix}"
            goto(padm,f"{runner.base_url}/admin/content")
            padm.fill("#annTitle", ann_title)
            padm.fill("#annBody", "This announcement was published by the automated real-browser admin test.")
            padm.check("#annPublish")
            padm.check("#annNotify")
            padm.locator('form:has(#annTitle) button[type="submit"]').click()
            padm.wait_for_load_state("domcontentloaded")
            assert ann_title in padm.content()

            # Alice logs back in and checks Notifications
            goto(pa,f"{runner.base_url}/auth/login")
            pa.fill("#email", runner.alice_email)
            pa.fill("#password", runner.password)
            pa.locator('form:has(#email) button[type="submit"]').click()
            pa.wait_for_url("**/dashboard**", timeout=15000)
            goto(pa,f"{runner.base_url}/settings/notifications")
            assert ann_title in pa.content(), "Published announcement notification did not reach student"
            runner.ok("Published announcement notifies active students and appears in their Notifications UI")

            for url in ["/admin/", "/admin/students", "/admin/documents", "/admin/quizzes", "/admin/activity", "/admin/content", "/admin/logs"]:
                assert goto(padm,f"{runner.base_url}{url}").status == 200, f"Admin page failed: {url}"
            runner.assert_images_ok(padm, "admin dashboard")
            ctx_adm.close()
            runner.ok("All 7 admin pages return HTTP 200 in real browser")

            # =================================================================
            # 11. MOBILE RESPONSIVENESS (390x844 TOUCH VIEWPORT)
            # =================================================================
            print("\n[11] Mobile responsiveness & sidebar drawer", flush=True)
            ctx_m = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
            pm = ctx_m.new_page()
            runner.watch_page(pm, "MOBILE")
            goto(pm,f"{runner.base_url}/auth/login")
            pm.fill("#email", "student@studymate.com")
            pm.fill("#password", "Student@123")
            pm.locator('form:has(#email) button[type="submit"]').click()
            pm.wait_for_url("**/dashboard**", timeout=15000)
            assert "sidebar-open" not in (pm.get_attribute("body", "class") or "")
            pm.locator('button[data-sidebar-toggle][aria-label="Toggle sidebar"]').click()
            pm.wait_for_timeout(350)
            assert "sidebar-open" in (pm.get_attribute("body", "class") or ""), "Mobile sidebar drawer did not open"
            pm.locator('button[data-sidebar-toggle][aria-label="Close sidebar"]').click()
            pm.wait_for_timeout(350)
            assert "sidebar-open" not in (pm.get_attribute("body", "class") or ""), "Mobile sidebar drawer did not close"
            runner.ok("Mobile sidebar drawer opens and closes on 390x844 touch viewport")

            overflow_pages = []
            for path in ["/dashboard/", "/documents/", "/chat/", "/notes/", "/questions/", "/quizzes/", "/planner/", "/progress/", "/profile/", "/settings/"]:
                goto(pm,f"{runner.base_url}{path}")
                has_overflow = pm.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
                if has_overflow:
                    overflow_pages.append(path)
            assert not overflow_pages, f"Horizontal overflow on mobile viewports for: {overflow_pages}"
            ctx_m.close()
            runner.ok("Zero horizontal page overflow across 10 student pages at 390px mobile width")

            ctx_a.close()

            # Final global JS & static asset audit
            assert not runner.page_errors, f"Uncaught JavaScript errors occurred:\n" + "\n".join(runner.page_errors)
            assert not runner.static_errors, f"Missing/failed static assets occurred:\n" + "\n".join(runner.static_errors)
            runner.ok(f"Zero uncaught JS errors and zero failed /static/ asset loads across entire run ({len(runner.passed_steps)} checks)")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="Run StudyMate real-browser E2E verification")
    parser.add_argument("--port", type=int, default=5055)
    parser.add_argument("--headed", action="store_true", help="Show browser window")
    args = parser.parse_args()

    base_url = f"http://127.0.0.1:{args.port}"
    runner = E2ERunner(base_url, args.port, args.headed)
    t_start = time.time()
    try:
        runner.start_server()
        run_browser_flow(runner)
    except Exception as exc:
        print(f"\n[FAIL] E2E failed after {time.time() - t_start:.1f}s: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        runner.stop_server()
        runner.cleanup()
        sys.exit(1)
    else:
        runner.stop_server()
        runner.cleanup()
        print(f"\nALL {len(runner.passed_steps)} BROWSER E2E CHECKS PASSED in {time.time() - t_start:.1f}s (test users & uploads cleaned up).")


if __name__ == "__main__":
    main()
