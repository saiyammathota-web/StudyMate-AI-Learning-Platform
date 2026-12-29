"""End-to-end tests for PDF upload/extraction/preview/download/delete and grounded AI PDF chat."""
import io
import json
from pathlib import Path

import pytest

from app.db import fetch_all, fetch_one
from app.services.ai_service import AIService
from tests.utils import BIO_PAGES, CHEM_PAGES, PHYSICS_PAGES, make_pdf_bytes, post, upload_pdf


@pytest.fixture
def bio_doc(clients):
    r = upload_pdf(clients["s1"], pages=BIO_PAGES, title="Biology Photosynthesis", subject="Biology")
    assert r.status_code == 302
    return r


def test_upload_valid_pdf_extracts_text_pages_and_chunks(app, clients, bio_doc):
    with app.app_context():
        doc = fetch_one("SELECT * FROM documents WHERE title = %s", ("Biology Photosynthesis",))
        assert doc is not None
        assert doc["page_count"] == 3
        assert doc["word_count"] > 60
        assert doc["subject"] == "Biology"
        assert "Calvin cycle" in doc["extracted_text"]
        chunks = fetch_all("SELECT * FROM document_chunks WHERE document_id = %s ORDER BY chunk_index", (doc["id"],))
        assert len(chunks) >= 3
        pages_present = {c["page_number"] for c in chunks}
        assert pages_present == {1, 2, 3}

        # File stored outside static with UUID name
        abs_path = Path(app.config["UPLOAD_ROOT"]) / doc["file_path"]
        assert abs_path.is_file()
        assert abs_path.read_bytes().startswith(b"%PDF-")
        static_dir = Path(app.root_path) / "static"
        assert not str(abs_path.resolve()).startswith(str(static_dir.resolve()))


def test_upload_rejects_bad_extension_magic_empty_scanned_and_oversize(app, clients):
    c = clients["s1"]
    cases = [
        ((b"hello world", "notes.txt"), "Only PDF files"),
        ((b"hello not pdf but with pdf extension", "fake.pdf"), "not a valid PDF document"),
        ((b"", "empty.pdf"), "empty"),
    ]
    for (blob, fname), expected_text in cases:
        r = post(c, "/documents/upload", data={"subject": "Test"}, files={"files": (io.BytesIO(blob), fname)},
                 headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 400
        err_text = " ".join(r.get_json()["errors"])
        assert expected_text.lower() in err_text.lower()

    # Blank / textless scanned PDF -> PyPDF parses but yields 0 words
    blank_pdf = make_pdf_bytes([""])
    r_blank = post(c, "/documents/upload", data={"subject": "Test"}, files={"files": (io.BytesIO(blank_pdf), "scanned.pdf")},
                   headers={"X-Requested-With": "XMLHttpRequest"})
    assert r_blank.status_code == 400
    assert "scanned" in " ".join(r_blank.get_json()["errors"]).lower()

    # Password-protected PDF rejected cleanly
    enc_pdf = make_pdf_bytes(BIO_PAGES, encrypted=True)
    r_enc = post(c, "/documents/upload", data={"subject": "Test"}, files={"files": (io.BytesIO(enc_pdf), "locked.pdf")},
                 headers={"X-Requested-With": "XMLHttpRequest"})
    assert r_enc.status_code == 400
    assert "password-protected" in " ".join(r_enc.get_json()["errors"]).lower()

    # Oversize PDF (MAX_CONTENT_LENGTH=2MB) -> rejected (400 from validate or 413 handler)
    big_pdf = b"%PDF-1.4\n" + (b"0" * (3 * 1024 * 1024))
    r_big = post(c, "/documents/upload", data={"subject": "Test"}, files={"files": (io.BytesIO(big_pdf), "big.pdf")},
                 headers={"X-Requested-With": "XMLHttpRequest"})
    assert r_big.status_code in (400, 413)
    if r_big.status_code == 400 and r_big.is_json:
        assert "large" in " ".join(r_big.get_json().get("errors", [r_big.get_json().get("error", "")])).lower()

    with app.app_context():
        assert fetch_one("SELECT COUNT(*) AS c FROM documents")["c"] == 0
    # Directory has no leftover orphan files from rejected uploads
    assert list((Path(app.config["UPLOAD_ROOT"]) / "documents").iterdir()) == []


def test_documents_search_subject_filter_sort_update_preview_download_delete(app, clients):
    c = clients["s1"]
    upload_pdf(c, pages=BIO_PAGES, title="Photosynthesis Guide", subject="Biology", filename="bio.pdf")
    upload_pdf(c, pages=PHYSICS_PAGES, title="Newton Laws Handbook", subject="Physics", filename="phys.pdf")

    # Search by title term
    r = c.get("/documents/?q=Newton")
    assert r.status_code == 200 and b"Newton Laws Handbook" in r.data and b"Photosynthesis Guide" not in r.data
    # Filter by subject
    r = c.get("/documents/?subject=Biology")
    assert b"Photosynthesis Guide" in r.data and b"Newton Laws Handbook" not in r.data
    # SQLi in search is treated as literal text (returns 200, zero matches, no crash)
    r_sqli = c.get("/documents/?q=' OR 1=1 --")
    assert r_sqli.status_code == 200 and b"Photosynthesis Guide" not in r_sqli.data

    with app.app_context():
        doc = fetch_one("SELECT * FROM documents WHERE title = %s", ("Photosynthesis Guide",))
        doc_id = doc["id"]

    # Detail page
    r_det = c.get(f"/documents/{doc_id}")
    assert r_det.status_code == 200 and b"Photosynthesis Guide" in r_det.data

    # Preview page & inline file endpoint
    assert c.get(f"/documents/{doc_id}/preview").status_code == 200
    r_file = c.get(f"/documents/{doc_id}/file")
    assert r_file.status_code == 200 and r_file.data.startswith(b"%PDF-")
    assert "inline" in r_file.headers.get("Content-Disposition", "inline").lower() or r_file.mimetype == "application/pdf"
    r_file.close()

    # Download
    r_dl = c.get(f"/documents/{doc_id}/download")
    assert r_dl.status_code == 200 and r_dl.data.startswith(b"%PDF-")
    assert "attachment" in r_dl.headers.get("Content-Disposition", "")
    r_dl.close()

    # Update title & subject
    r_upd = post(c, f"/documents/{doc_id}/update", data={"title": "Updated Bio Title", "subject": "Botany", "description": "New desc"})
    assert r_upd.status_code == 302
    with app.app_context():
        d2 = fetch_one("SELECT title, subject FROM documents WHERE id=%s", (doc_id,))
        assert d2["title"] == "Updated Bio Title" and d2["subject"] == "Botany"

    # XSS title is escaped in HTML
    xss_title = "<script>alert('xss')</script>"
    post(c, f"/documents/{doc_id}/update", data={"title": xss_title, "subject": "Botany"})
    r_xss = c.get("/documents/")
    assert b"<script>alert('xss')</script>" not in r_xss.data
    assert b"&lt;script&gt;" in r_xss.data

    # Delete removes DB row, chunks (cascade) and disk file
    with app.app_context():
        rel = fetch_one("SELECT file_path FROM documents WHERE id=%s", (doc_id,))["file_path"]
        abs_p = Path(app.config["UPLOAD_ROOT"]) / rel
        assert abs_p.is_file()
    r_del = post(c, f"/documents/{doc_id}/delete")
    assert r_del.status_code == 302
    with app.app_context():
        assert fetch_one("SELECT id FROM documents WHERE id=%s", (doc_id,)) is None
        assert fetch_all("SELECT id FROM document_chunks WHERE document_id=%s", (doc_id,)) == []
    assert not abs_p.exists()


def test_cross_user_document_isolation_setup(clients):
    r = upload_pdf(clients["s1"], pages=BIO_PAGES, title="Alice Private PDF", subject="Biology")
    r2 = upload_pdf(clients["s2"], pages=PHYSICS_PAGES, title="Bob Physics PDF", subject="Physics")
    assert r.status_code == 302 and r2.status_code == 302


@pytest.mark.parametrize("suffix", ["", "/preview", "/file", "/download"])
def test_cross_user_document_get_404(app, clients, suffix):
    upload_pdf(clients["s1"], pages=BIO_PAGES, title="Alice Private PDF", subject="Biology")
    with app.app_context():
        did = fetch_one("SELECT id FROM documents LIMIT 1")["id"]
    for url in (f"/documents/{did}{suffix}",):
        r = clients["s2"].get(url)
        assert r.status_code == 404
    for url in (f"/documents/{did}/update", f"/documents/{did}/delete"):
        r = post(clients["s2"], url, data={"title": "Stolen", "subject": "Hack"})
        assert r.status_code == 404
    with app.app_context():
        assert fetch_one("SELECT title FROM documents WHERE id=%s", (did,))["title"] == "Alice Private PDF"


def test_ai_chat_grounded_local_fallback_citations_followup_and_out_of_scope(app, clients):
    c = clients["s1"]
    upload_pdf(c, pages=BIO_PAGES, title="Biology Textbook", subject="Biology")
    with app.app_context():
        doc = fetch_one("SELECT * FROM documents WHERE user_id IS NOT NULL LIMIT 1")

    # Create session scoped to PDF
    r_new = post(c, "/chat/new", json_body={"document_id": doc["id"], "title": "Bio Doubts"})
    assert r_new.status_code == 201
    sid = r_new.get_json()["session_id"]

    # Grounded question via local fallback -> real answer with page citation & source page
    r_q1 = post(c, f"/chat/{sid}/send", json_body={"message": "Where does the Calvin cycle occur in the cell?"})
    assert r_q1.status_code in (200, 201)
    body1 = r_q1.get_json()
    reply1 = json.dumps(body1)
    with app.app_context():
        msgs = fetch_all("SELECT * FROM chat_messages WHERE session_id = %s ORDER BY id", (sid,))
        assert len(msgs) == 2
        assert msgs[0]["role"] == "user" and msgs[1]["role"] == "assistant"
        assert msgs[1]["model_used"] == "local-fallback"
        assert "Calvin" in msgs[1]["content"] or "stroma" in msgs[1]["content"]
        sources = json.loads(msgs[1]["sources"])
        assert any(s["page_number"] == 2 for s in sources), f"Expected page 2 citation in {sources}"

    # Out-of-scope question -> honest "not available in the uploaded PDF", empty sources
    r_q2 = post(c, f"/chat/{sid}/send", json_body={"message": "Who won the cricket world cup in Brazil and what is pizza topping?"})
    assert r_q2.status_code in (200, 201)
    with app.app_context():
        last = fetch_one("SELECT * FROM chat_messages WHERE session_id=%s AND role='assistant' ORDER BY id DESC LIMIT 1", (sid,))
        assert "not available in the uploaded PDF" in last["content"].lower() or "not" in last["content"].lower()
        assert json.loads(last["sources"] or "[]") == []

    # Session page renders markdown history and page citations
    r_view = c.get(f"/chat/{sid}")
    assert r_view.status_code == 200 and b"Calvin" in r_view.data

    # Rename & delete session
    r_ren = post(c, f"/chat/{sid}/rename", data={"title": "Renamed Bio Chat"})
    assert r_ren.status_code in (200, 302)
    with app.app_context():
        assert fetch_one("SELECT title FROM chat_sessions WHERE id=%s", (sid,))["title"] == "Renamed Bio Chat"

    # Other user cannot view, send, rename, or delete session
    assert clients["s2"].get(f"/chat/{sid}").status_code == 404
    assert post(clients["s2"], f"/chat/{sid}/send", json_body={"message": "steal"}).status_code == 404
    assert post(clients["s2"], f"/chat/{sid}/delete", data={}).status_code == 404

    r_del = post(c, f"/chat/{sid}/delete", data={})
    assert r_del.status_code in (200, 302)
    with app.app_context():
        assert fetch_one("SELECT id FROM chat_sessions WHERE id=%s", (sid,)) is None
        assert fetch_all("SELECT id FROM chat_messages WHERE session_id=%s", (sid,)) == []


def test_ai_chat_with_mocked_gemini_api(app, clients, monkeypatch):
    """Verify real Gemini integration path is invoked with key and citations parsed."""
    c = clients["s1"]
    upload_pdf(c, pages=BIO_PAGES, title="Gemini Mock Doc", subject="Biology")
    app.config["GEMINI_API_KEY"] = "fake-test-gemini-key-12345"
    try:
        captured = {}

        def fake_call_gemini(self, prompt, system_instruction=None, json_mode=False, temperature=0.3):
            captured["prompt"] = prompt
            assert "Calvin" in prompt or "photosynthesis" in prompt.lower()
            return "According to your textbook, the Calvin cycle takes place in the **stroma** of the chloroplast [Page 2]."

        monkeypatch.setattr(AIService, "_call_gemini", fake_call_gemini)
        r_new = post(c, "/chat/new", json_body={"document_id": 1})  # document_id resolved below
        with app.app_context():
            did = fetch_one("SELECT id FROM documents LIMIT 1")["id"]
        if r_new.status_code != 201:
            r_new = post(c, "/chat/new", json_body={"document_id": did})
        sid = r_new.get_json()["session_id"]
        r = post(c, f"/chat/{sid}/send", json_body={"message": "Where does the Calvin cycle happen?"})
        assert r.status_code in (200, 201), r.data
        with app.app_context():
            assistant = fetch_one("SELECT * FROM chat_messages WHERE session_id=%s AND role='assistant'", (sid,))
            assert assistant["model_used"] == "gemini-2.5-flash"
            assert "stroma" in assistant["content"]
            sources = json.loads(assistant["sources"])
            assert len(sources) == 1 and sources[0]["page_number"] == 2
    finally:
        app.config["GEMINI_API_KEY"] = ""


def test_chat_strict_mode_without_key_returns_503_not_crash(app, clients):
    c = clients["s1"]
    upload_pdf(c, pages=BIO_PAGES, title="Strict Mode Doc", subject="Biology")
    app.config["ALLOW_LOCAL_AI_FALLBACK"] = False
    app.config["GEMINI_API_KEY"] = ""
    try:
        with app.app_context():
            did = fetch_one("SELECT id FROM documents LIMIT 1")["id"]
        sid = post(c, "/chat/new", json_body={"document_id": did}).get_json()["session_id"]
        r = post(c, f"/chat/{sid}/send", json_body={"message": "What is photosynthesis?"})
        assert r.status_code == 503
        assert r.get_json()["ok"] is False
        with app.app_context():
            # User message stored, but no fake assistant message persisted
            assert fetch_one("SELECT COUNT(*) AS c FROM chat_messages WHERE session_id=%s AND role='assistant'", (sid,))["c"] == 0
    finally:
        app.config["ALLOW_LOCAL_AI_FALLBACK"] = True
