"""PDF validation, text extraction (PyPDF), chunking, and secure file storage."""
import io
import os
import re
import uuid
from pathlib import Path

from flask import current_app
from pypdf import PdfReader
from werkzeug.utils import secure_filename


class PDFProcessingError(Exception):
    """Raised when an uploaded file is not a readable, text-bearing PDF."""


def allowed_pdf_filename(filename):
    return bool(filename) and "." in filename and filename.rsplit(".", 1)[1].lower() in current_app.config["ALLOWED_PDF_EXTENSIONS"]


def clean_display_title(raw_title, fallback_filename):
    title = (raw_title or "").strip()
    if not title:
        fallback = secure_filename(fallback_filename or "document.pdf")
        title = fallback[:-4] if fallback.lower().endswith(".pdf") else fallback
        title = title.replace("_", " ").replace("-", " ").strip()
    title = re.sub(r"\s+", " ", title)
    return title[:200] or "Untitled Document"


def normalize_page_text(text):
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out = []
    blank = 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank <= 1:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    return "\n".join(out).strip()


def _split_sentences_or_blocks(text):
    # Keep paragraph/line boundaries and sentence endings
    pieces = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in pieces if p and p.strip()]


def chunk_page_text(page_text, page_number, start_index, chunk_size=1300, overlap=200):
    """Create overlapping chunks from ONE page so page citations stay exact."""
    text = normalize_page_text(page_text)
    if not text:
        return [], start_index

    sentences = _split_sentences_or_blocks(text)
    chunks = []
    buf = ""

    def hard_wrap(segment, max_len):
        words = segment.split()
        wrapped, cur = [], ""
        for w in words:
            if cur and len(cur) + len(w) + 1 > max_len:
                wrapped.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            wrapped.append(cur)
        return wrapped

    idx = start_index
    for sentence in sentences:
        if len(sentence) > chunk_size:
            if buf.strip():
                chunks.append((idx, buf.strip()))
                idx += 1
                buf = ""
            for piece in hard_wrap(sentence, chunk_size):
                chunks.append((idx, piece))
                idx += 1
            # overlap tail from the last piece for continuity
            if chunks:
                prev = chunks[-1][1]
                buf = prev[-overlap:] if len(prev) > overlap else prev
            continue

        candidate = f"{buf}\n{sentence}".strip() if buf else sentence
        if len(candidate) <= chunk_size:
            buf = candidate
        else:
            chunks.append((idx, buf.strip()))
            idx += 1
            tail = buf.strip()[-overlap:] if overlap and len(buf.strip()) > overlap else buf.strip()
            # Avoid cutting overlap mid-word when possible
            if tail and " " in tail and len(tail) == overlap:
                tail = tail.split(" ", 1)[1]
            buf = f"{tail} {sentence}".strip() if tail else sentence

    if buf.strip() and (not chunks or buf.strip() != chunks[-1][1]):
        # Avoid tiny duplicate tail chunks
        if chunks and len(buf.strip()) < 120 and buf.strip() in chunks[-1][1]:
            pass
        else:
            chunks.append((idx, buf.strip()))

    result = []
    for cidx, content in chunks:
        result.append({
            "chunk_index": cidx,
            "page_number": page_number,
            "content": content,
            "char_count": len(content),
        })
    next_index = (result[-1]["chunk_index"] + 1) if result else start_index
    return result, next_index


def extract_pdf_data(pdf_bytes):
    """Extract text page by page using PyPDF and build page-tagged chunks.

    Raises PDFProcessingError for encrypted, corrupted, or textless scanned PDFs.
    """
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise PDFProcessingError("The file could not be parsed as a valid PDF. It may be corrupted.") from exc

    try:
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:
                raise PDFProcessingError("This PDF is password-protected. Please remove the password and upload again.") from exc
            if not unlocked:
                raise PDFProcessingError("This PDF is password-protected. Please upload an unlocked PDF.")

        num_pages = len(reader.pages)
        if num_pages == 0:
            raise PDFProcessingError("The PDF contains no pages.")
        if num_pages > 1000:
            raise PDFProcessingError("PDFs with more than 1,000 pages are not supported.")

        all_chunks = []
        page_texts = []
        idx = 0
        for pno in range(1, num_pages + 1):
            try:
                raw = reader.pages[pno - 1].extract_text() or ""
            except Exception:
                raw = ""
            clean = normalize_page_text(raw)
            page_texts.append(clean)
            page_chunks, idx = chunk_page_text(clean, pno, idx)
            all_chunks.extend(page_chunks)
    except PDFProcessingError:
        raise
    except Exception as exc:
        raise PDFProcessingError(f"Unable to read pages from this PDF: {exc}") from exc

    full_text = "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(page_texts) if t)
    word_count = len(re.findall(r"\b\w+\b", " ".join(page_texts)))

    if not all_chunks or word_count < 5:
        raise PDFProcessingError(
            "No selectable text could be extracted from this PDF. It may be a scanned/image-only document; "
            "please upload a text-based PDF."
        )

    return {
        "page_count": num_pages,
        "word_count": word_count,
        "full_text": full_text,
        "pages": page_texts,
        "chunks": all_chunks,
    }


def validate_uploaded_pdf(file_storage):
    """Validate extension, size, and magic bytes before reading with PyPDF.

    Returns (pdf_bytes, error_message). If error_message is not None, pdf_bytes is None.
    """
    if file_storage is None or not file_storage.filename:
        return None, "Please choose a PDF file to upload."
    if not allowed_pdf_filename(file_storage.filename):
        return None, "Only PDF files (.pdf) are allowed."

    stream = file_storage.stream
    try:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(0)
    except Exception:
        size = 0

    max_bytes = current_app.config["MAX_CONTENT_LENGTH"]
    if size and size > max_bytes:
        mb = current_app.config.get("MAX_UPLOAD_MB", 16)
        return None, f"File is too large. Maximum allowed size is {mb} MB."

    data = stream.read()
    if not data:
        return None, "The uploaded file is empty."
    if len(data) > max_bytes:
        mb = current_app.config.get("MAX_UPLOAD_MB", 16)
        return None, f"File is too large. Maximum allowed size is {mb} MB."
    # PDF header '%PDF-' should appear within the first 1024 bytes per PDF spec
    if b"%PDF-" not in data[:1024]:
        return None, "The uploaded file is not a valid PDF document."
    return data, None


def _safe_join_inside(root: Path, rel_path: str) -> Path:
    root_resolved = root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ValueError("Invalid file path.")
    return candidate


def document_absolute_path(rel_path):
    return _safe_join_inside(Path(current_app.config["UPLOAD_ROOT"]), rel_path)


def store_document_pdf(pdf_bytes):
    """Persist PDF bytes outside the static directory with an unguessable filename."""
    stored_filename = f"{uuid.uuid4().hex}.pdf"
    rel_path = f"documents/{stored_filename}"
    full_path = document_absolute_path(rel_path)
    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_bytes(pdf_bytes)
    return rel_path, stored_filename, len(pdf_bytes)


def remove_stored_file(rel_path):
    if not rel_path:
        return
    try:
        full_path = document_absolute_path(rel_path)
        if full_path.is_file():
            full_path.unlink()
    except Exception:
        current_app.logger.exception("Failed to remove stored file %s", rel_path)


def save_avatar_image(file_storage):
    """Validate and save a profile picture. Returns (filename, error)."""
    if file_storage is None or not file_storage.filename:
        return None, "Please choose an image file."
    data = file_storage.read()
    if not data:
        return None, "The uploaded image is empty."
    if len(data) > current_app.config["MAX_AVATAR_BYTES"]:
        mb = current_app.config["MAX_AVATAR_BYTES"] / (1024 * 1024)
        return None, f"Profile picture must be {mb:g} MB or smaller."
    if len(data) < 16:
        return None, "The uploaded file is not a valid image."

    ext = None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        ext = "gif"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    if not ext:
        return None, "Only PNG, JPG, GIF, or WEBP images are allowed."

    # Fully decode-verify with Pillow so a forged magic header + script payload is rejected.
    try:
        from io import BytesIO
        from PIL import Image, UnidentifiedImageError

        expected_format = {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "webp": "WEBP"}[ext]
        with Image.open(BytesIO(data)) as img:
            if img.format != expected_format:
                return None, "Image content does not match its file format."
            img.verify()
        with Image.open(BytesIO(data)) as img:
            img.load()
            if img.width > 8000 or img.height > 8000 or img.width * img.height > 40_000_000:
                return None, "Image dimensions are too large."
    except Exception:
        return None, "The uploaded file is not a valid, readable image."

    filename = f"{uuid.uuid4().hex}.{ext}"
    dest_dir = Path(current_app.config["UPLOAD_ROOT"]) / "avatars"
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / filename).write_bytes(data)
    return filename, None


def avatar_absolute_path(filename):
    safe = secure_filename(filename or "")
    if not safe or safe != filename or "/" in filename or "\\" in filename:
        return None
    dest_dir = Path(current_app.config["UPLOAD_ROOT"]) / "avatars"
    candidate = (dest_dir / safe).resolve()
    if not candidate.is_relative_to(dest_dir.resolve()):
        return None
    return candidate


def delete_avatar_image(filename):
    path = avatar_absolute_path(filename)
    if path and path.is_file():
        try:
            path.unlink()
        except Exception:
            current_app.logger.exception("Failed to delete avatar %s", filename)
