#!/usr/bin/env python3
"""Seed demo admin, demo student, real sample PDFs, notes, questions, quizzes, planner data.

Usage:
    python scripts/seed_demo.py
    # or via Flask CLI:
    flask --app run.py seed-demo
"""
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fpdf import FPDF
from werkzeug.security import generate_password_hash

from app.db import fetch_one, insert, tx, update
from app.security import record_activity
from app.services.ai_service import get_ai_service
from app.services.pdf_service import extract_pdf_data, store_document_pdf

SAMPLE_TOPICS = {
    "photosynthesis": {
        "filename": "Biology_Photosynthesis_Notes.pdf",
        "title": "Photosynthesis and Plant Energetics",
        "subject": "Biology",
        "pages": [
            [
                "Photosynthesis is the biological process by which green plants, algae, and cyanobacteria convert light energy into chemical energy stored in glucose molecules.",
                "Photosynthesis occurs primarily inside chloroplasts, which contain the green pigment chlorophyll. Chlorophyll absorbs photons most efficiently in the blue and red regions of the visible spectrum.",
                "The overall balanced equation of photosynthesis is six molecules of carbon dioxide plus six molecules of water yielding one molecule of glucose and six molecules of oxygen, powered by light energy.",
                "Photosynthesis is divided into two main stages: the light-dependent reactions and the light-independent reactions, commonly known as the Calvin cycle.",
                "Light-dependent reactions take place in the thylakoid membranes of the chloroplast. During these reactions, water molecules are split in a process called photolysis, releasing oxygen gas as a byproduct.",
                "Photolysis supplies electrons that travel through the electron transport chain. As electrons move downhill energetically, adenosine triphosphate (ATP) and reduced nicotinamide adenine dinucleotide phosphate (NADPH) are produced.",
            ],
            [
                "The Calvin cycle occurs in the stroma, which is the fluid-filled space surrounding the thylakoids inside a chloroplast.",
                "Carbon fixation is the first phase of the Calvin cycle. The enzyme RuBisCO catalyzes the attachment of carbon dioxide to ribulose-1,5-bisphosphate, a five-carbon sugar commonly abbreviated as RuBP.",
                "The Calvin cycle uses ATP and NADPH generated during the light-dependent reactions to reduce three-carbon compounds into glyceraldehyde-3-phosphate, abbreviated G3P.",
                "For every three molecules of carbon dioxide fixed, one molecule of G3P exits the cycle and can be used by the plant to synthesize glucose, sucrose, or starch for long-term energy storage.",
                "Stomata are tiny adjustable pores located mainly on the lower epidermis of leaves. Stomata regulate gas exchange by allowing carbon dioxide to enter the leaf and oxygen and water vapor to exit.",
                "Guard cells surround each stoma and control pore opening through turgor pressure changes driven by potassium ion transport and osmotic water movement.",
            ],
            [
                "Environmental factors strongly influence the rate of photosynthesis. The three primary limiting factors are light intensity, carbon dioxide concentration, and temperature.",
                "According to the law of limiting factors proposed by Frederick Blackman, the rate of a physiological process is limited by the factor that is nearest to its minimum required value.",
                "At low light intensities, increasing light proportionally increases the photosynthetic rate until another factor, such as carbon dioxide concentration, becomes limiting.",
                "C3 plants such as wheat and rice fix carbon dioxide directly into a three-carbon compound through RuBisCO. However, RuBisCO can also bind oxygen, causing photorespiration, which wastes energy.",
                "C4 plants such as maize and sugarcane minimize photorespiration by spatially separating carbon fixation into mesophyll cells and bundle-sheath cells using the enzyme PEP carboxylase.",
                "CAM plants such as cacti and pineapples open their stomata at night to fix carbon dioxide into organic acids, reducing water loss in arid desert environments.",
            ],
        ],
    },
    "databases": {
        "filename": "ComputerScience_Database_Systems.pdf",
        "title": "Relational Database Systems and Normalization",
        "subject": "Computer Science",
        "pages": [
            [
                "A database management system (DBMS) is software that enables users to define, create, maintain, and control access to structured collections of interrelated data.",
                "Relational database systems organize data into tables consisting of rows and columns. Each table represents an entity set, and each row represents a single entity instance.",
                "A primary key is a column or combination of columns that uniquely identifies every tuple in a relation. A primary key cannot contain NULL values.",
                "A foreign key is an attribute in one table that references the primary key of another table. Foreign keys enforce referential integrity across related relations.",
                "Structured Query Language (SQL) is the standard declarative language used to query and manipulate relational databases. SQL commands are grouped into DDL, DML, DCL, and TCL categories.",
                "Data Definition Language (DDL) includes commands such as CREATE, ALTER, and DROP, whereas Data Manipulation Language (DML) includes SELECT, INSERT, UPDATE, and DELETE.",
            ],
            [
                "Database normalization is the systematic process of organizing table structures to reduce data redundancy and eliminate insertion, update, and deletion anomalies.",
                "First Normal Form (1NF) requires that every attribute in a relation contains only atomic, indivisible values and that there are no repeating groups.",
                "Second Normal Form (2NF) requires that a relation be in 1NF and that every non-prime attribute be fully functionally dependent on the entire primary key, eliminating partial dependencies.",
                "Third Normal Form (3NF) requires that a relation be in 2NF and that no non-prime attribute be transitively dependent on the primary key.",
                "Boyce-Codd Normal Form (BCNF) is a stronger version of 3NF in which every non-trivial functional dependency X to Y requires X to be a superkey.",
                "Indexing is a data structure technique used to speed up data retrieval operations. A B-tree index maintains sorted key values allowing logarithmic time lookups instead of full table scans.",
            ],
            [
                "ACID properties guarantee reliable processing of database transactions. ACID stands for Atomicity, Consistency, Isolation, and Durability.",
                "Atomicity ensures that a transaction is treated as an indivisible unit of work: either all operations commit successfully or none of them are applied.",
                "Consistency ensures that a transaction brings the database from one valid state to another, preserving all predefined integrity constraints and triggers.",
                "Isolation ensures that concurrent execution of transactions leaves the database in the same state as if the transactions were executed sequentially one after another.",
                "Durability guarantees that once a transaction has been committed, its changes remain permanently recorded even in the event of a power failure or system crash.",
                "Common SQL join operations include INNER JOIN, which returns matching rows in both tables, LEFT JOIN, which returns all rows from the left table with matched right rows, and FULL OUTER JOIN, which returns all rows from both tables.",
            ],
        ],
    },
}


def _make_sample_pdf(pages):
    pdf = FPDF()
    pdf.set_auto_page_break(auto=False, margin=20)
    pdf.set_margins(18, 18, 18)
    for pno, paragraphs in enumerate(pages, 1):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 15)
        pdf.set_text_color(40, 40, 90)
        pdf.cell(0, 10, f"StudyMate Sample Study Material - Page {pno}", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        pdf.set_font("Helvetica", "", 11.5)
        pdf.set_text_color(20, 20, 20)
        for para in paragraphs:
            pdf.multi_cell(0, 7, text=para, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)
    return bytes(pdf.output())


def _ensure_user(full_name, username, email, password, role="student"):
    existing = fetch_one("SELECT * FROM users WHERE LOWER(email) = %s OR LOWER(username) = %s", (email.lower(), username.lower()))
    if existing:
        return existing["id"], False
    with tx() as cur:
        cur.execute(
            """INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified, college, course, semester, bio)
               VALUES (%s, %s, %s, %s, %s, 1, 1, %s, %s, %s, %s)""",
            (
                full_name, username, email.lower(), generate_password_hash(password), role,
                "Greenfield Institute of Technology", "B.Sc. Computer Science", "4",
                "Passionate learner preparing for semester exams with StudyMate.",
            ),
        )
        uid = cur.lastrowid
        cur.execute("INSERT INTO user_settings (user_id) VALUES (%s)", (uid,))
    return uid, True


def _seed_documents(uid, force=False):
    from app.db import fetch_all

    existing = fetch_all("SELECT id FROM documents WHERE user_id = %s", (uid,))
    if existing and not force:
        return existing

    doc_ids = []
    for key, spec in SAMPLE_TOPICS.items():
        pdf_bytes = _make_sample_pdf(spec["pages"])
        data = extract_pdf_data(pdf_bytes)
        rel_path, stored_name, fsize = store_document_pdf(pdf_bytes)
        orig_name = spec["filename"]
        doc_id = insert(
            """INSERT INTO documents
               (user_id, title, original_filename, stored_filename, file_path, file_size, page_count, word_count, subject, description, extracted_text)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                uid, spec["title"], orig_name, stored_name, rel_path, fsize,
                data["page_count"], data["word_count"], spec["subject"],
                f"Sample {spec['subject']} lecture notes seeded by StudyMate.", data["full_text"],
            ),
        )
        for ch in data["chunks"]:
            insert(
                "INSERT INTO document_chunks (document_id, chunk_index, page_number, content, char_count) VALUES (%s, %s, %s, %s, %s)",
                (doc_id, ch["chunk_index"], ch["page_number"], ch["content"], ch["char_count"]),
            )
        record_activity("upload_pdf", f"Uploaded PDF '{spec['title']}' ({data['page_count']} pages)", user_id=uid)
        doc_ids.append(doc_id)
    return doc_ids


def _seed_chat_notes_questions(uid, doc_ids):
    from app.db import fetch_all

    chunks = fetch_all(
        "SELECT dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, d.title AS document_title FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE dc.document_id = %s ORDER BY dc.chunk_index",
        (doc_ids[0],),
    )
    ai = get_ai_service()

    # Chat session + exchange
    if not fetch_one("SELECT id FROM chat_sessions WHERE user_id = %s", (uid,)):
        sid = insert(
            "INSERT INTO chat_sessions (user_id, document_id, title, subject) VALUES (%s, %s, %s, %s)",
            (uid, doc_ids[0], "Light reactions and Calvin cycle", "Biology"),
        )
        insert(
            "INSERT INTO chat_messages (session_id, user_id, role, content) VALUES (%s, %s, 'user', %s)",
            (sid, uid, "What happens during the light-dependent reactions?"),
        )
        answer, model_used, sources = ai.chat_answer("What happens during the light-dependent reactions?", chunks[:6])
        insert(
            "INSERT INTO chat_messages (session_id, user_id, role, content, sources, model_used) VALUES (%s, %s, 'assistant', %s, %s, %s)",
            (sid, uid, answer, json.dumps(sources), model_used),
        )
        record_activity("chat_question", "Asked AI tutor: What happens during the light-dependent reactions?", user_id=uid)

    # Notes (two types)
    if not fetch_one("SELECT id FROM generated_notes WHERE user_id = %s", (uid,)):
        for ntype, doc_idx in (("short", 0), ("key_points", 1)):
            c = fetch_all(
                "SELECT dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, d.title AS document_title FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE dc.document_id = %s ORDER BY dc.chunk_index",
                (doc_ids[doc_idx],),
            )
            title, content, model_used = ai.generate_notes(ntype, c)
            insert(
                "INSERT INTO generated_notes (user_id, document_id, title, subject, notes_type, content, model_used) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uid, doc_ids[doc_idx], title, SAMPLE_TOPICS[list(SAMPLE_TOPICS.keys())[doc_idx]]["subject"], ntype, content, model_used),
            )
            record_activity("generate_notes", f"Generated {ntype} notes: {title}", user_id=uid)

    # Questions batch
    if not fetch_one("SELECT id FROM generated_questions WHERE user_id = %s", (uid,)):
        import uuid

        qlist, model_used = ai.generate_questions(["mcq", "short_answer", "true_false"], 9, "medium", chunks, topic="Photosynthesis")
        bid = uuid.uuid4().hex
        for q in qlist:
            insert(
                """INSERT INTO generated_questions (user_id, document_id, batch_id, topic, question_type, difficulty, question_text, options, answer, explanation, marks, model_used)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    uid, doc_ids[0], bid, "Photosynthesis", q["question_type"], "medium",
                    q["question_text"], json.dumps(q["options"]) if q["options"] else None,
                    q["answer"], q.get("explanation"), q.get("marks", 1), model_used,
                ),
            )
        record_activity("generate_questions", f"Generated {len(qlist)} medium question(s)", user_id=uid)

    # Quiz + completed attempts with varied scores for charts
    quiz_ids = []
    for idx, doc_id in enumerate(doc_ids):
        c = fetch_all(
            "SELECT dc.id, dc.document_id, dc.chunk_index, dc.page_number, dc.content, d.title AS document_title FROM document_chunks dc JOIN documents d ON d.id = dc.document_id WHERE dc.document_id = %s ORDER BY dc.chunk_index",
            (doc_id,),
        )
        title, mcqs, model_used = ai.generate_quiz(5, "medium", c)
        existing_q = fetch_one("SELECT id FROM quizzes WHERE user_id = %s AND document_id = %s", (uid, doc_id))
        if existing_q:
            quiz_ids.append(existing_q["id"])
            continue
        with tx() as cur:
            cur.execute(
                """INSERT INTO quizzes (user_id, document_id, title, subject, topic, difficulty, total_questions, duration_minutes, pass_percentage, source)
                   VALUES (%s, %s, %s, %s, %s, 'medium', %s, 10, 60, 'ai')""",
                (uid, doc_id, title[:200], SAMPLE_TOPICS[list(SAMPLE_TOPICS.keys())[idx]]["subject"], list(SAMPLE_TOPICS.keys())[idx], len(mcqs)),
            )
            qid = cur.lastrowid
            for order, q in enumerate(mcqs, 1):
                cur.execute(
                    "INSERT INTO quiz_questions (quiz_id, question_order, question_text, options, correct_index, explanation, marks) VALUES (%s,%s,%s,%s,%s,%s,1)",
                    (qid, order, q["question_text"], json.dumps(q["options"]), q["correct_index"], q.get("explanation")),
                )
        quiz_ids.append(qid)

    if not fetch_one("SELECT id FROM quiz_attempts WHERE user_id = %s", (uid,)):
        # Three attempts over past days with improving scores
        scores_plan = [(0, 2, 4), (1, 3, 5), (0, 4, 6)]
        for qidx, correct_n, days_ago in scores_plan:
            qid = quiz_ids[qidx % len(quiz_ids)]
            qrows = fetch_one("SELECT total_questions, pass_percentage FROM quizzes WHERE id = %s", (qid,))
            from app.services.quiz_service import get_quiz_questions

            qq = get_quiz_questions(qid, include_answers=True)
            total = len(qq)
            answers = {}
            for i, q in enumerate(qq):
                answers[str(q["id"])] = q["correct_index"] if i < correct_n else (q["correct_index"] + 1) % 4
            score = min(correct_n, total)
            pct = round(score / max(1, total) * 100, 2)
            started = datetime.now() - timedelta(days=days_ago, minutes=8)
            submitted = started + timedelta(minutes=6, seconds=30)
            insert(
                """INSERT INTO quiz_attempts (quiz_id, user_id, status, answers, correct_count, total_questions, score, max_score, percentage, passed, time_taken_seconds, started_at, submitted_at)
                   VALUES (%s, %s, 'submitted', %s, %s, %s, %s, %s, %s, %s, 390, %s, %s)""",
                (qid, uid, json.dumps(answers), score, total, score, total, pct, 1 if pct >= 60 else 0, started, submitted),
            )
            record_activity("quiz_completed", f"Completed practice quiz — {pct:.0f}% ({score}/{total})", user_id=uid)


def _seed_planner_progress(uid):
    from datetime import timedelta as td

    subjects_spec = [
        ("Biology", "#10b981", 21, 20.0),
        ("Computer Science", "#6366f1", 30, 30.0),
        ("Mathematics", "#f59e0b", 45, 25.0),
    ]
    subj_ids = {}
    for name, color, exam_days, target_h in subjects_spec:
        row = fetch_one("SELECT id FROM subjects WHERE user_id = %s AND name = %s", (uid, name))
        if row:
            subj_ids[name] = row["id"]
        else:
            subj_ids[name] = insert(
                "INSERT INTO subjects (user_id, name, color, exam_date, target_hours) VALUES (%s, %s, %s, %s, %s)",
                (uid, name, color, date.today() + td(days=exam_days), target_h),
            )

    if not fetch_one("SELECT id FROM study_tasks WHERE user_id = %s", (uid,)):
        today = date.today()
        tasks_spec = [
            ("Biology", "Revise light-dependent reactions & chlorophyll absorption", -1, "completed", "high", "revision"),
            ("Computer Science", "Practice SQL JOIN and GROUP BY queries", 0, "completed", "high", "study"),
            ("Biology", "Memorize Calvin cycle steps and RuBisCO role", 0, "pending", "high", "exam_prep"),
            ("Computer Science", "Review normalization: 1NF, 2NF, 3NF and BCNF examples", 1, "pending", "medium", "study"),
            ("Mathematics", "Solve 20 calculus integration problems", 2, "pending", "medium", "assignment"),
            ("Biology", "Take a timed mock quiz on photosynthesis limiting factors", 3, "pending", "low", "exam_prep"),
        ]
        for sname, title, offset, status, prio, ttype in tasks_spec:
            completed_at = datetime.combine(today + td(days=offset), time(16, 30)) if status == "completed" else None
            insert(
                """INSERT INTO study_tasks (user_id, subject_id, title, task_type, priority, due_date, estimated_minutes, status, completed_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (uid, subj_ids[sname], title, ttype, prio, today + td(days=offset), 45, status, completed_at),
            )

    if not fetch_one("SELECT id FROM study_sessions WHERE user_id = %s", (uid,)):
        mins_by_day = [95, 120, 60, 140, 110, 75, 50, 90, 130, 105, 60, 80, 115, 40]
        for i, mins in enumerate(mins_by_day):
            d = date.today() - td(days=len(mins_by_day) - 1 - i)
            insert(
                "INSERT INTO study_sessions (user_id, activity_type, duration_seconds, activity_date) VALUES (%s, %s, %s, %s)",
                (uid, "reading" if i % 2 == 0 else "notes", mins * 60, d),
            )


def seed_demo_data(app):
    with app.app_context():
        from scripts.db_tools import ensure_admin

        admin_id = ensure_admin(app)
        student_pw = app.config.get("DEMO_STUDENT_PASSWORD", "Student@123")
        student_email = app.config.get("DEMO_STUDENT_EMAIL", "student@studymate.com")
        uid, created = _ensure_user(
            "Aarav Sharma", "student", student_email, student_pw, role="student"
        )
        if created:
            insert(
                "INSERT INTO notifications (user_id, title, message, type, link_url) VALUES (%s, %s, %s, 'info', %s)",
                (uid, "Welcome to StudyMate!", "Your demo library, planner, and quizzes are pre-loaded. Explore the AI PDF Chatbot and Quiz Section.", "/dashboard"),
            )
        doc_ids = _seed_documents(uid)
        _seed_chat_notes_questions(uid, doc_ids)
        _seed_planner_progress(uid)
        return {
            "admin_email": app.config["ADMIN_EMAIL"],
            "student_email": student_email,
            "student_password": student_pw,
            "student_created": created,
            "documents": len(doc_ids),
        }


def main():
    from app import create_app

    app = create_app()
    summary = seed_demo_data(app)
    print("Demo data seeded successfully:")
    for k, v in summary.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
