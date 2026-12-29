"""Markdown rendering (sanitized), plain-text conversion, and PDF export."""
import io
import re
from pathlib import Path

import bleach
import markdown as md_lib
from flask import Response, send_file
from fpdf import FPDF
from werkzeug.utils import secure_filename

ALLOWED_TAGS = [
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "strong", "em", "b", "i",
    "code", "pre", "blockquote", "table", "thead", "tbody", "tr", "th", "td", "hr", "br", "a",
]
ALLOWED_ATTRS = {
    "a": ["href", "title"],
    "th": ["align"],
    "td": ["align"],
}


def render_markdown_html(text):
    """Render Markdown to sanitized HTML safe for Jinja |safe display."""
    raw_html = md_lib.markdown(text or "", extensions=["extra", "sane_lists"])
    clean_html = bleach.clean(raw_html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS, strip=True)
    # Make links safe and tables responsive
    clean_html = clean_html.replace("<a ", '<a target="_blank" rel="noopener noreferrer" ')
    clean_html = clean_html.replace("<table>", '<table class="table table-bordered table-sm align-middle mb-3">')
    return clean_html


def markdown_to_plain_text(text):
    t = text or ""
    t = re.sub(r"^```[\w]*\n", "", t, flags=re.M)
    t = t.replace("```", "")
    t = re.sub(r"^\s*#{1,6}\s*", "", t, flags=re.M)
    t = t.replace("**", "").replace("__", "").replace("`", "")
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"^\s*[-*+]\s+\[ \]\s+", "  [ ] ", t, flags=re.M)
    t = re.sub(r"^\s*[-*+]\s+", "  • ", t, flags=re.M)
    t = re.sub(r"^\s*\|", "", t, flags=re.M)
    t = re.sub(r"\|\s*$", "", t, flags=re.M)
    # Remove markdown table separator lines
    lines = [ln for ln in t.splitlines() if not re.fullmatch(r"[\s:\-\|]+", ln or "-")]
    return "\n".join(lines).strip()


def _find_unicode_fonts():
    candidates = [
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
        (Path("C:/Windows/Fonts/calibri.ttf"), Path("C:/Windows/Fonts/calibrib.ttf")),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"), Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")),
    ]
    for reg, bold in candidates:
        if reg.is_file():
            return str(reg), str(bold if bold.is_file() else reg)
    return None, None


def _pdf_safe(s, unicode_mode):
    if unicode_mode:
        # Replace symbols missing in standard Arial with clear text equivalents
        return s.replace("✓", "[Yes]").replace("✔", "[Yes]").replace("•", "-")
    return s.encode("latin-1", "replace").decode("latin-1")


class StudyMatePDF(FPDF):
    def __init__(self, title, author="StudyMate AI"):
        super().__init__()
        self.doc_title = title
        self.author_name = author
        self.regular_path, self.bold_path = _find_unicode_fonts()
        self.unicode_mode = bool(self.regular_path)
        if self.unicode_mode:
            self.add_font("SMFont", "", self.regular_path)
            self.add_font("SMFont", "B", self.bold_path)
            self.family_name = "SMFont"
        else:
            self.family_name = "Helvetica"
        self.set_margins(16, 16, 16)
        self.set_auto_page_break(auto=True, margin=18)

    def header(self):
        if self.page_no() == 1:
            return
        self.set_font(self.family_name, "", 8)
        self.set_text_color(120, 120, 140)
        self.cell(0, 6, "StudyMate - AI-Powered Smart Learning Platform", align="L")
        self.ln(6)

    def footer(self):
        self.set_y(-14)
        self.set_font(self.family_name, "", 8)
        self.set_text_color(130, 130, 150)
        self.cell(0, 8, f"Page {self.page_no()}", align="C")


def build_pdf_bytes(title, markdown_or_text, subtitle=None, is_markdown=True):
    """Render notes / question sets to a clean multi-page PDF."""
    pdf = StudyMatePDF(title)
    pdf.add_page()

    def write_line(text, size=10.5, bold=False, space_after=2.5, indent=0, color=(35, 35, 50)):
        clean = _pdf_safe(text, pdf.unicode_mode)
        pdf.set_text_color(*color)
        style = "B" if bold and pdf.unicode_mode else ("B" if bold else "")
        pdf.set_font(pdf.family_name, style, size)
        orig_lm = pdf.l_margin
        if indent:
            pdf.set_left_margin(orig_lm + indent)
            pdf.set_x(pdf.l_margin)
        w = pdf.w - pdf.l_margin - pdf.r_margin
        pdf.multi_cell(w, size * 0.55, text=clean, align="L", new_x="LMARGIN", new_y="NEXT")
        if indent:
            pdf.set_left_margin(orig_lm)
            pdf.set_x(orig_lm)
        if space_after:
            pdf.ln(space_after)

    # Banner title
    write_line(title, size=17, bold=True, space_after=1.5, color=(79, 70, 229))
    if subtitle:
        write_line(subtitle, size=9.5, space_after=3, color=(100, 110, 130))
    # Divider line
    pdf.set_draw_color(79, 70, 229)
    pdf.set_line_width(0.6)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(4)

    body = markdown_to_plain_text(markdown_or_text) if is_markdown else (markdown_or_text or "")
    for raw_line in body.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            pdf.ln(1.8)
            continue
        if line.startswith("• "):
            write_line(line, size=10.5, indent=4, space_after=1.5)
        elif re.match(r"^\s*\d+\.", line) or line.strip().startswith("[ ]"):
            write_line(line, size=10.5, indent=3, space_after=1.5)
        elif line.count(" | ") >= 1:
            # Clean table rows into readable label: value pairs
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if len(cells) >= 2:
                write_line(f"{cells[0]}: {' — '.join(cells[1:])}", size=10, indent=2, space_after=1.5)
            else:
                write_line(line, size=10, space_after=1.5)
        else:
            # Heuristic for heading-ish lines stripped of markdown
            is_heading = len(line) < 95 and not line.endswith(".") and len(line.split()) <= 12
            write_line(line, size=11.5 if is_heading else 10.5, bold=is_heading, space_after=2.5)

    out = pdf.output()
    if isinstance(out, bytearray):
        return bytes(out)
    if isinstance(out, str):
        return out.encode("latin-1")
    return bytes(out)


def send_download(filename_base, content_text, fmt="md", subtitle=None):
    """Return a Flask download Response in 'pdf', 'txt', or 'md' format."""
    safe_base = secure_filename(filename_base or "studymate-export")[:80] or "studymate-export"
    fmt = (fmt or "md").lower()
    if fmt == "pdf":
        data = build_pdf_bytes(safe_base.replace("-", " "), content_text, subtitle=subtitle, is_markdown=True)
        buf = io.BytesIO(data)
        return send_file(buf, mimetype="application/pdf", as_attachment=True, download_name=f"{safe_base}.pdf")
    if fmt == "txt":
        text_out = markdown_to_plain_text(content_text)
    else:
        text_out = content_text or ""
        fmt = "md"
    resp = Response(text_out.encode("utf-8"), mimetype="text/plain; charset=utf-8")
    resp.headers["Content-Disposition"] = f'attachment; filename="{safe_base}.{fmt}"'
    return resp
