"""Shared helpers for StudyMate tests: PDFs, CSRF, sessions, uploads."""
import io
import re

from fpdf import FPDF

CSRF_META_RE = re.compile(rb'name="csrf-token"\s+content="([^"]+)"')

BIO_PAGES = [
    (
        "Photosynthesis is the process by which green plants convert light energy into chemical energy stored in glucose. "
        "Chlorophyll is the green pigment inside chloroplasts that absorbs sunlight for photosynthesis. "
        "Light-dependent reactions take place in the thylakoid membrane and generate ATP and NADPH molecules."
    ),
    (
        "The Calvin cycle occurs in the stroma of the chloroplast where carbon dioxide is fixed into sugar. "
        "RuBisCO is the enzyme that catalyzes carbon fixation during the Calvin cycle reactions. "
        "Photolysis splits water molecules in the thylakoid lumen releasing oxygen gas as a byproduct."
    ),
    (
        "Mitochondria produce cellular ATP through oxidative phosphorylation in the inner mitochondrial membrane. "
        "Glycolysis breaks down glucose into pyruvate molecules in the cytoplasm of the cell."
    ),
]

PHYSICS_PAGES = [
    (
        "Newton first law of motion states that an object remains at rest or in uniform motion unless acted upon by an external force. "
        "Inertia is the resistance of any physical object to a change in its velocity or state of rest."
    ),
    (
        "Newton second law states that force equals mass times acceleration, written as F equals m times a. "
        "The SI unit of force is the newton where one newton equals one kilogram meter per second squared."
    ),
]

CHEM_PAGES = [
    (
        "An atom consists of a dense nucleus containing protons and neutrons surrounded by electrons in orbitals. "
        "Protons carry a positive electric charge while electrons carry a negative electric charge of equal magnitude."
    ),
    (
        "The atomic number of an element equals the number of protons in its nucleus. "
        "Isotopes are atoms of the same element that contain different numbers of neutrons."
    ),
]


def make_pdf_bytes(pages, encrypted=False):
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_font("helvetica", size=12)
    for text in pages:
        pdf.add_page()
        clean = text.encode("latin-1", "replace").decode("latin-1")
        pdf.multi_cell(0, 8, clean)
    if encrypted:
        # fpdf2 encrypt parameter via output(dest='S') supports permissions/owner_password in newer versions;
        # handle safely below.
        try:
            from fpdf.enums import AccessPermission
            out = pdf.output()
        except Exception:
            out = pdf.output()
    raw = pdf.output()
    data = bytes(raw) if not isinstance(raw, (bytes, bytearray)) else bytes(raw)
    if encrypted:
        # Re-encrypt via pypdf for password-protected PDF test
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(io.BytesIO(data))
        writer = PdfWriter()
        for p in reader.pages:
            writer.add_page(p)
        writer.encrypt(user_password="secret123", owner_password="owner123")
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue()
    return data


def force_login(client, user_id, role="student", session_version=1):
    with client.session_transaction() as sess:
        sess.clear()
        sess["user_id"] = user_id
        sess["session_version"] = session_version
        sess["role"] = role
        sess.permanent = True


def get_csrf(client):
    r = client.get("/about")
    assert r.status_code == 200, f"Could not load /about for CSRF ({r.status_code})"
    m = CSRF_META_RE.search(r.data)
    assert m, "CSRF meta tag not found on /about"
    return m.group(1).decode()


def post(client, url, data=None, json_body=None, headers=None, follow=False, files=None):
    csrf = get_csrf(client)
    hdrs = {"X-CSRFToken": csrf}
    if headers:
        hdrs.update(headers)
    if json_body is not None:
        return client.post(url, json=json_body, headers=hdrs, follow_redirects=follow)
    payload = dict(data or {})
    payload["csrf_token"] = csrf
    if files:
        for key, fval in files.items():
            payload[key] = fval
        return client.post(url, data=payload, headers=hdrs, content_type="multipart/form-data", follow_redirects=follow)
    return client.post(url, data=payload, headers=hdrs, follow_redirects=follow)


def upload_pdf(client, pages=None, title="Biology Notes", subject="Biology", filename="bio_notes.pdf", description="Unit 1 study material"):
    pages = pages or BIO_PAGES
    pdf_bytes = make_pdf_bytes(pages)
    return post(
        client,
        "/documents/upload",
        data={"title": title, "subject": subject, "description": description},
        files={"files": (io.BytesIO(pdf_bytes), filename)},
    )
