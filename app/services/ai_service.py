"""AI integration for StudyMate.

Primary engine: Google Gemini via the official ``google-genai`` SDK.
Fallback engine (optional, enabled by ALLOW_LOCAL_AI_FALLBACK): deterministic local
extractive NLP over the uploaded document chunks so that PDF processing, chat,
notes, questions, and quizzes remain fully usable in offline/demo environments.
Every result records ``model_used`` so the UI can clearly display which engine ran.
"""
import json
import math
import random
import re
from collections import Counter

from flask import current_app

from .retrieval import STOPWORDS, tokenize


class AIUnavailableError(Exception):
    """Raised when Gemini fails and local fallback is disabled or inappropriate."""


NOTES_TYPES = {
    "short": "Short Notes",
    "detailed": "Detailed Notes",
    "topic_wise": "Topic-wise Notes",
    "definitions": "Important Definitions",
    "key_points": "Key Points",
    "exam_prep": "Exam Preparation Notes",
}

QUESTION_TYPES = {
    "mcq": ("Multiple Choice", 1),
    "short_answer": ("Short Answer", 2),
    "long_answer": ("Long Answer", 5),
    "important_exam": ("Important Exam", 5),
    "true_false": ("True or False", 1),
    "fill_blanks": ("Fill in the Blanks", 1),
}

DIFFICULTIES = {"easy", "medium", "hard"}


# ---------------------------------------------------------------------------
# Text helpers for grounding & fallback synthesis
# ---------------------------------------------------------------------------
def _extract_sentences(chunks):
    """Yield (sentence, page_number, document_id) from chunks, deduplicated."""
    seen = set()
    out = []
    for ch in chunks:
        content = ch.get("content") or ""
        parts = re.split(r"(?<=[.!?])\s+|\n+", content)
        for part in parts:
            s = re.sub(r"^[\s•*\-–—]+|^\d+[.)]\s*", "", part.strip())
            s = " ".join(s.split())
            if len(s.split()) < 5 or len(s) < 25:
                continue
            # Skip pure page headers/footers like 'Page 2'
            if re.fullmatch(r"(?i)page\s*\d+(\s*of\s*\d+)?", s):
                continue
            key = s.lower()[:160]
            if key in seen:
                continue
            seen.add(key)
            out.append((s, ch.get("page_number", 1), ch.get("document_id")))
    return out


def _word_freq(sentences):
    freq = Counter()
    for s, _, _ in sentences:
        freq.update(set(tokenize(s)))
    return freq


def _rank_sentences(sentences, focus_topic=None):
    freq = _word_freq(sentences)
    focus_words = set(tokenize(focus_topic)) if focus_topic else set()
    ranked = []
    n = max(1, len(sentences))
    for idx, (s, page, doc_id) in enumerate(sentences):
        words = tokenize(s)
        if not words:
            continue
        raw_score = sum(freq[w] for w in set(words))
        score = raw_score / math.sqrt(len(words))
        if focus_words:
            overlap = len(focus_words & set(words))
            if overlap == 0:
                score *= 0.25
            else:
                score += overlap * 3.0
        # Definitions & enumerations are high-value study material
        if re.search(r"\b(is|are|refers to|defined as|means|consists of|comprises|includes)\b", s, re.I):
            score *= 1.18
        # Mild position preference (earlier sentences often introduce concepts)
        score *= (1 + 0.15 * (1 - idx / n))
        ranked.append((score, s, page, doc_id))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return ranked


def _extract_definitions(sentences):
    """Extract (term, definition, page) tuples using linguistic patterns."""
    defs = []
    seen_terms = set()
    pattern = re.compile(
        r"^([A-Z][A-Za-z0-9\s\-/&]{1,55}?)\s+(?:is|are|refers to|is defined as|means|can be defined as)\s+(?:an?\s+|the\s+)?(.{15,320}?)\.?$",
        re.U,
    )
    general_pattern = re.compile(
        r"^([A-Za-z][A-Za-z0-9\s\-/&]{1,50}?)\s+(?:is|are|refers to|means)\s+(?:an?\s+|the\s+)?(.{15,320}?)\.?$",
        re.U,
    )
    for s, page, _ in sentences:
        s_clean = s.strip().rstrip(".")
        m = pattern.match(s_clean) or general_pattern.match(s_clean)
        if not m:
            continue
        term = m.group(1).strip()
        definition = m.group(2).strip()
        if len(term.split()) > 6 or len(term) < 3:
            continue
        if term.lower() in {"this", "these", "it", "they", "he", "she", "there", "which", "that", "in", "for", "the process", "it also"}:
            continue
        # Avoid pronouns or vague starts in definitions
        if definition.lower().startswith(("it ", "this ", "they ")):
            continue
        key = term.lower()
        if key in seen_terms:
            continue
        seen_terms.add(key)
        defs.append((term, definition, page))
    return defs


def _key_terms(sentences, limit=14):
    freq = Counter()
    display = {}
    for s, _, _ in sentences:
        for w in re.findall(r"\b[A-Za-z][A-Za-z\-]{3,}\b", s):
            lw = w.lower()
            if lw in STOPWORDS:
                continue
            freq[lw] += 1
            display.setdefault(lw, w)
    # Prefer capitalized multi-occurrence terms
    return [display[k] for k, c in freq.most_common(limit * 3) if c >= 2][:limit]


def _clip(text, max_len):
    text = " ".join((text or "").split())
    if len(text) <= max_len:
        return text
    cut = text[:max_len].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + "..."


def _clean_option_text(opt):
    s = str(opt or "").strip()
    s = re.sub(r"^\s*(?:option\s*)?[A-Da-d]\s*[.):\u2013-]\s+(?=\S)", "", s, flags=re.I) if len(s) > 3 else s
    return s.strip()


def _unique_strings(items):
    out, seen = [], set()
    for it in items or []:
        s = " ".join(str(it).split())
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# Gemini AI Service
# ---------------------------------------------------------------------------
class AIService:
    def __init__(self, app=None):
        cfg = (app or current_app).config
        self.api_key = cfg.get("GEMINI_API_KEY", "")
        self.model_name = cfg.get("GEMINI_MODEL", "gemini-2.5-flash")
        self.timeout_seconds = int(cfg.get("AI_TIMEOUT_SECONDS", 60))
        self.allow_fallback = bool(cfg.get("ALLOW_LOCAL_AI_FALLBACK", True))
        self.fallback_label = "local-fallback"
        self._client = None

    # ---------------- Gemini plumbing ----------------
    def _get_client(self):
        if self._client is None:
            from google import genai
            from google.genai import types

            self._client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000),
            )
        return self._client

    def _call_gemini(self, prompt, system_instruction=None, json_mode=False, temperature=0.3):
        if not self.api_key:
            raise AIUnavailableError("GEMINI_API_KEY is not configured.")

        from google.genai import types

        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=8192,
        )
        if system_instruction:
            config.system_instruction = system_instruction
        if json_mode:
            config.response_mime_type = "application/json"

        response = self._get_client().models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=config,
        )

        text = getattr(response, "text", None)
        if not text:
            # Fallback traversal of candidates/parts
            candidates = getattr(response, "candidates", None) or []
            parts_text = []
            for cand in candidates:
                content = getattr(cand, "content", None)
                for part in (getattr(content, "parts", None) or []):
                    ptxt = getattr(part, "text", None)
                    if ptxt:
                        parts_text.append(ptxt)
            text = "\n".join(parts_text)
        if not text or not text.strip():
            raise AIUnavailableError("Gemini returned an empty response.")
        return text.strip()

    @staticmethod
    def _parse_json_block(text):
        """Robustly extract a JSON object from raw model text (handles ```json fences)."""
        cleaned = (text or "").strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        # Locate outermost braces/brackets
        starts = [i for i in (cleaned.find("{"), cleaned.find("[")) if i != -1]
        if not starts:
            raise AIUnavailableError("No JSON object found in AI response.")
        start = min(starts)
        end_obj = cleaned.rfind("}")
        end_arr = cleaned.rfind("]")
        end = max(end_obj, end_arr)
        if end <= start:
            raise AIUnavailableError("Malformed JSON response from AI.")
        try:
            return json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise AIUnavailableError(f"Invalid JSON returned by AI: {exc}") from exc

    def _generate_json(self, prompt, system_instruction, validator, repair_hint):
        """Call Gemini expecting JSON; validate & repair once on schema failure."""
        last_error = None
        for attempt in range(2):
            extra = "" if attempt == 0 else f"\n\nIMPORTANT: Your previous response was rejected because: {last_error}. Return ONLY valid JSON matching the required schema. {repair_hint}"
            try:
                raw = self._call_gemini(prompt + extra, system_instruction=system_instruction, json_mode=True)
                data = self._parse_json_block(raw)
                return validator(data)
            except Exception as exc:
                last_error = str(exc)
                current_app.logger.warning("Gemini JSON attempt %s failed: %s", attempt + 1, exc)
        raise AIUnavailableError(f"Gemini did not return valid structured output: {last_error}")

    def _run_with_fallback(self, fn_gemini, fn_fallback):
        """Run Gemini first; fall back to local engine if allowed."""
        if self.api_key:
            try:
                return fn_gemini(), self.model_name
            except Exception as exc:
                current_app.logger.warning("Gemini request failed (%s). Fallback allowed=%s", exc, self.allow_fallback)
                last_exc = exc
        else:
            last_exc = AIUnavailableError("GEMINI_API_KEY is not set.")

        if self.allow_fallback:
            result = fn_fallback()
            return result, self.fallback_label
        raise AIUnavailableError(
            "Gemini AI is currently unavailable or not configured. Please set a valid GEMINI_API_KEY "
            "in your .env file, or enable ALLOW_LOCAL_AI_FALLBACK for offline mode."
        ) from last_exc

    # ================= 1. PDF CHAT =================
    def chat_answer(self, question, chunks, history=None):
        """Answer a question grounded in PDF chunks.

        Returns (answer_markdown, model_used, sources_payload).
        """
        history = history or []
        if not chunks:
            msg = (
                "I couldn't find any study material for this chat yet. Please upload a PDF in **My Documents** "
                "and select it here so I can answer questions based on your material."
            )
            return msg, "system", []

        from .retrieval import build_sources_payload, retrieve_relevant_chunks

        prompt_chunks = (
            retrieve_relevant_chunks(chunks, question, history=history, top_k=6)
            if len(chunks) > 8 else chunks
        )
        sources = build_sources_payload(prompt_chunks)
        orig_chunks = chunks
        chunks = prompt_chunks
        def _gemini():
            context_blocks = []
            for i, ch in enumerate(chunks, 1):
                title = ch.get("document_title") or ch.get("title") or "Document"
                context_blocks.append(
                    f"[Excerpt {i} | Source: {title} | Page {ch.get('page_number', 1)}]\n{ch['content']}"
                )
            context_text = "\n\n".join(context_blocks)

            history_lines = []
            for m in history[-8:]:
                role_label = "Student" if m.get("role") == "user" else "Tutor"
                history_lines.append(f"{role_label}: {_clip(m.get('content', ''), 900)}")
            history_text = "\n".join(history_lines) if history_lines else "(No previous messages — this is the first question.)"

            prompt = f"""You are StudyMate AI Tutor, a friendly, rigorous college study assistant.

STRICT GROUNDING RULES:
1. Answer ONLY using facts found in the DOCUMENT EXCERPTS below.
2. If the student's question cannot be answered from the excerpts (or asks about an unrelated topic), clearly state that the information is not available in the uploaded PDF document(s), and briefly suggest what related topics from the excerpts they could ask about instead. Never invent facts outside the PDF.
3. Cite source pages inline using the format [Page X] whenever you state facts from a page.
4. Use the CONVERSATION HISTORY to understand follow-up questions (pronouns like "it", "that", or requests to elaborate). Do not repeat long prior answers unnecessarily.
5. Format answers clearly in Markdown with short headings, bullet points, and bold key terms where helpful. Keep the answer well-structured and easy for a student to study.

DOCUMENT EXCERPTS:
{context_text}

CONVERSATION HISTORY:
{history_text}

STUDENT QUESTION:
{question}

Provide a clear, accurate, well-structured study answer grounded in the excerpts above."""

            answer = self._call_gemini(prompt, temperature=0.2)
            # If Gemini honestly said info isn't present, don't attach misleading "used" sources
            if re.search(r"(not (?:available|mentioned|found|present|discussed|in)|not contain|does not (?:mention|contain|provide)|not include)", answer, re.I):
                # Still attach chunks considered as 'searched pages' if small, else empty
                non_null_pages = sorted({c.get("page_number") for c in chunks if c.get("page_number")})
                if len(non_null_pages) > 8:
                    return answer, sources[:0]
            # Prefer sources matching pages cited in [Page N]
            cited_pages = {int(p) for p in re.findall(r"\[Page\s+(\d+)\]", answer, flags=re.I)}
            if cited_pages:
                filtered = [s for s in sources if s["page_number"] in cited_pages]
                if filtered:
                    return answer, filtered
            return answer, sources

        def _fallback():
            from .retrieval import build_sources_payload

            ql = question.lower()
            if re.search(r"\b(what topics|list topics|summarize|summary|overview|main points|key points|about this document)\b", ql):
                sentences = _extract_sentences(chunks)
                ranked = _rank_sentences(sentences)[:7]
                if not ranked:
                    return "The uploaded document does not contain enough readable text to summarize.", []
                bullets = [f"- {s} *[Page {p}]*" for _, s, p, _ in ranked]
                pages = sorted({p for _, _, p, _ in ranked})
                return (
                    "### Document Overview\n"
                    "Based on your PDF, here are the key ideas covered:\n\n"
                    + "\n".join(bullets)
                    + f"\n\n**Relevant pages:** {', '.join(str(p) for p in pages)}",
                    [s for s in sources if s["page_number"] in pages][:5],
                )

            used_chunks = chunks
            sentences = _extract_sentences(used_chunks)
            ranked = _rank_sentences(sentences, focus_topic=question)
            top_score = ranked[0][0] if ranked else 0
            # Relevance threshold: at least 2 distinct non-stopword query terms or strong match
            q_words = set(tokenize(question))
            best_overlap = 0
            for _, s, _, _ in ranked[:5]:
                overlap = len(q_words & set(tokenize(s)))
                best_overlap = max(best_overlap, overlap)

            if not ranked or (best_overlap < 1 and top_score < 12):
                pages = sorted({c.get("page_number") for c in chunks if c.get("page_number")})[:12]
                related_terms = _key_terms(sentences, limit=5)
                suggestion = (
                    f" Some related topics covered in your document include **{', '.join(related_terms)}**."
                    if related_terms else ""
                )
                return (
                    "**The information for your question is not available in the uploaded PDF document(s).**\n\n"
                    "I searched the document content and couldn't find relevant passages addressing this question."
                    + suggestion
                    + "\n\nTry rephrasing your question using terms from the PDF, or upload a document that covers this topic.",
                    [],
                )

            selected = ranked[:4]
            # Group into concise explanatory answer with page citations
            used_pages = sorted({p for _, _, p, _ in selected})
            header = f"### Based on your PDF"
            body_lines = []
            for idx, (_, s, p, _) in enumerate(selected, 1):
                body_lines.append(f"- {s} **[Page {p}]**")
            answer = (
                f"{header}\n\n"
                f"Here is what your study material says about **{_clip(question, 80)}**:\n\n"
                + "\n".join(body_lines)
                + "\n\n**Summary:** " + selected[0][1] + f" [Page {selected[0][2]}]"
            )
            return answer, [s for s in sources if s["page_number"] in used_pages][:5]

        try:
            (answer, final_sources), model_used = self._run_with_fallback(_gemini, _fallback)
        finally:
            chunks = orig_chunks
        return answer, model_used, final_sources

    # ================= 2. NOTES GENERATOR =================
    def generate_notes(self, notes_type, chunks, topic=None, subject=None):
        """Generate study notes. Returns (title, markdown_content, model_used)."""
        if notes_type not in NOTES_TYPES:
            notes_type = "short"
        label = NOTES_TYPES[notes_type]
        doc_titles = sorted({ch.get("document_title") or ch.get("title") or "Study Material" for ch in chunks})
        default_title = f"{topic.strip()} – {label}" if topic and topic.strip() else f"{label}: {', '.join(doc_titles)[:80]}"

        def _context(max_chars=24000):
            parts, total = [], 0
            for ch in chunks:
                t = ch.get("document_title") or ch.get("title") or "Document"
                block = f"[Page {ch.get('page_number', 1)} | {t}]\n{ch['content']}"
                if total + len(block) > max_chars:
                    break
                parts.append(block)
                total += len(block)
            return "\n\n".join(parts)

        instructions_by_type = {
            "short": "Create concise short notes (350–550 words) with: a 2–3 sentence overview, 8–12 crisp bullet-point key takeaways, and a short 'Quick Terms' section. Use clear ## headings.",
            "detailed": "Create comprehensive detailed study notes (800–1300 words) organized into logical ## headings and ### subheadings, with thorough explanations, step-by-step breakdowns of processes, examples from the material, and a short summary section.",
            "topic_wise": "Organize notes strictly by TOPIC. Identify the 4–7 major topics in the material and give each a '## Topic Name' heading, followed by a brief concept explanation and structured bullet points with important facts, formulas, or relationships.",
            "definitions": "Extract every important term, concept, or acronym in the material and present a Markdown table '| Term | Definition | Page |' with clear, precise definitions. Aim for 12–25 terms. Follow with a short 'Commonly Confused Terms' comparison section.",
            "key_points": "Produce high-yield key points grouped under 4–6 thematic ## headings as punchy bullet points. Highlight formulas, dates, numbers, cause-effect links, and must-remember facts in **bold**.",
            "exam_prep": "Create exam preparation notes containing: (1) '## High-Yield Summary', (2) '## Must-Know Definitions' with precise definitions, (3) '## Likely 2–3 Mark Short Questions' with answer outlines, (4) '## Likely 5–10 Mark Long / Essay Questions' with structured answer points, and (5) '## Last-Minute Revision Checklist' using Markdown '- [ ]' checkboxes.",
        }

        def _gemini():
            prompt = f"""Create {label} for a college student based ONLY on the source material below.
{f'Specific focus topic / scope: {topic}' if topic else 'Cover the most important concepts from the material.'}
{f'Subject: {subject}' if subject else ''}

Requirements:
- {instructions_by_type[notes_type]}
- Ground every statement in the provided source text. Do not invent facts outside it.
- Mention page references where useful, e.g. [Page 2].
- Return clean, well-formatted Markdown (use #, ##, ### headings, bullet lists, **bold**, and tables where suitable).

Return ONLY a JSON object with this exact schema:
{{
  "title": "Concise, descriptive title for the notes",
  "content_markdown": "Full markdown formatted notes content (no outer code fence)"
}}

SOURCE MATERIAL:
{_context()}"""
            raw = self._call_gemini(prompt, temperature=0.35)
            data = self._parse_json_block(raw)
            if not isinstance(data, dict):
                raise AIUnavailableError("Expected JSON object for notes.")
            md = str(data.get("content_markdown") or data.get("content") or "").strip()
            title = str(data.get("title") or default_title).strip()[:220]
            if len(md) < 40:
                raise AIUnavailableError("Generated notes content was too short or empty.")
            return title, md

        def _fallback():
            return self._fallback_notes(notes_type, default_title, chunks, topic, label)

        (title, md), model_used = self._run_with_fallback(_gemini, _fallback)
        return title[:220], md, model_used

    def _fallback_notes(self, notes_type, default_title, chunks, topic, label):
        sentences = _extract_sentences(chunks)
        ranked = _rank_sentences(sentences, focus_topic=topic)
        defs = _extract_definitions(sentences)
        pages_all = sorted({c.get("page_number") for c in chunks if c.get("page_number")})

        def ref(pages):
            return ", ".join(str(p) for p in sorted(set(pages)))

        if notes_type == "definitions":
            md_lines = [f"# {label}", "", f"**Source pages:** {ref(pages_all)}", "", "| Term | Definition | Page |", "| --- | --- | --- |"]
            if defs:
                for term, definition, page in defs[:28]:
                    md_lines.append(f"| **{term}** | {definition} | {page} |")
            else:
                terms = _key_terms(sentences, 12)
                for t in terms:
                    match = next(((s, p) for s, p, _ in sentences if t.lower() in s.lower()), ("No precise definition in source.", 1))
                    md_lines.append(f"| **{t}** | {_clip(match[0], 220)} | {match[1]} |")
            md_lines += ["", "## Commonly Confused / Related Terms", ""]
            terms_used = [d[0] for d in defs[:8]] or _key_terms(sentences, 6)
            for i in range(0, len(terms_used) - 1, 2):
                md_lines.append(f"- **{terms_used[i]} vs {terms_used[i + 1]}:** Review each definition above and note how their scope and function differ.")
            return default_title, "\n".join(md_lines)

        if notes_type == "short":
            top = ranked[:12]
            overview = " ".join(s for _, s, _, _ in top[:2])
            bullets = [f"- {s} *[Page {p}]*" for _, s, p, _ in top[2:10]] or [f"- {s}" for s in [overview]]
            terms_md = ", ".join(f"**{d[0]}**" for d in defs[:5]) or ", ".join(f"**{t}**" for t in _key_terms(sentences, 5))
            md = (
                f"# {default_title}\n\n"
                f"## Overview\n{overview}\n\n"
                f"## Key Takeaways\n" + "\n".join(bullets) + "\n\n"
                f"## Quick Terms to Remember\n{terms_md or 'Review highlighted concepts in the source pages.'}\n"
            )
            return default_title, md

        if notes_type == "key_points":
            concepts = [x for x in ranked[:22]]
            facts = [(s, p) for s, p, _ in sentences if re.search(r"\d|%|percent|first|second|step|stage", s, re.I)][:10]
            concepts_md = "\n".join(f"- **{_clip(_first_phrase(s), 50)}:** {s} *[Page {p}]*" for _, s, p, _ in concepts[:14])
            facts_md = "\n".join(f"- {s} *[Page {p}]*" for s, p in facts) or "- Focus on the core definitions and relationships listed above."
            defs_md = "\n".join(f"- **{t}:** {d} *[Page {p}]*" for t, d, p in defs[:10]) or "- Re-read the key concept definitions in your document."
            md = (
                f"# {default_title}\n\n"
                f"## Core Concepts\n{concepts_md}\n\n"
                f"## Important Facts, Numbers & Sequences\n{facts_md}\n\n"
                f"## Essential Definitions\n{defs_md}\n"
            )
            return default_title, md

        # Group sentences into thematic clusters by shared top keywords
        terms = _key_terms(sentences, limit=6)
        clusters = {t: [] for t in terms}
        used = set()
        for score, s, p, _ in ranked[:40]:
            sl = s.lower()
            placed = False
            for t in terms:
                if t.lower() in sl and len(clusters[t]) < 8:
                    if (t, s[:40]) not in used:
                        clusters[t].append((s, p))
                        used.add((t, s[:40]))
                    placed = True
                    break
            if not placed and "general" not in clusters and len(used) < 12:
                clusters.setdefault("Core Ideas", []).append((s, p))
                used.add(("General", s[:40]))
        clusters = {k: v for k, v in clusters.items() if v}

        if notes_type == "topic_wise":
            sections = [f"# {default_title}", ""]
            for topic_name, items in list(clusters.items())[:6]:
                pages = ref([p for _, p in items])
                sections.append(f"## Topic: {topic_name}  ")
                sections.append(f"*Referenced pages: {pages}*")
                sections.append("")
                for s, p in items[:5]:
                    sections.append(f"- {s} **[Page {p}]**")
                sections.append("")
            return default_title, "\n".join(sections)

        if notes_type == "detailed":
            sections = [f"# {default_title}", "", f"## Detailed Explanation & Study Guide", ""]
            for idx, (topic_name, items) in enumerate(list(clusters.items())[:6], 1):
                sections.append(f"### {idx}. {topic_name}")
                lead_s, lead_p = items[0]
                sections.append(f"{lead_s} [Page {lead_p}]")
                sections.append("")
                sections.append("**Key points to understand:**")
                for s, p in items[1:]:
                    sections.append(f"- {s} *[Page {p}]*")
                related_defs = [d for d in defs if d[0].lower() in topic_name.lower() or topic_name.lower() in d[0].lower()]
                if related_defs:
                    t, d, p = related_defs[0]
                    sections.append(f"- **Definition check — {t}:** {d} [Page {p}]")
                sections.append("")
            sections.append("## Summary Recap")
            for s, p, _ in [ (r[1], r[2], r[3]) for r in ranked[:3] ]:
                sections.append(f"- {s} [Page {p}]")
            return default_title, "\n".join(sections)

        # exam_prep
        top = ranked[:15]
        short_qs, long_qs = [], []
        for i, (term, definition, page) in enumerate(defs[:8], 1):
            short_qs.append(f"{i}. **Define {term}.**  \n   *Answer outline:* {definition} [Page {page}]")
        if len(short_qs) < 5:
            for i, (_, s, p, _) in enumerate(top[len(short_qs):8], len(short_qs) + 1):
                short_qs.append(f"{i}. **Explain briefly:** {_clip(_first_phrase(s), 70)}.  \n   *Answer outline:* {s} [Page {p}]")
        cluster_items = list(clusters.items())[:4]
        for i, (topic_name, items) in enumerate(cluster_items, 1):
            pts = "<br>".join(f"• {s} [Page {p}]" for s, p in items[:4])
            long_qs.append(f"{i}. **Discuss the key principles and significance of {topic_name}.**  \n   *Key points to include:*<br>{pts}")

        checklist = "\n".join(f"- [ ] Can explain **{t}** in my own words ({d[:80]}...)" for t, d, _ in defs[:6])
        if not checklist:
            checklist = "\n".join(f"- [ ] Review and recall key point #{i}" for i in range(1, 7))
        md = (
            f"# {default_title}\n\n"
            f"## High-Yield Summary\n" + "\n".join(f"- {s} *[Page {p}]*" for _, s, p, _ in top[:8]) + "\n\n"
            f"## Must-Know Definitions\n" + "\n".join(f"- **{t}:** {d} [Page {p}]" for t, d, p in defs[:10]) + "\n\n"
            f"## Likely Short-Answer Questions (2–3 Marks)\n" + ("\n".join(short_qs[:6]) or "Review core concepts above.") + "\n\n"
            f"## Likely Long-Answer / Essay Questions (5–10 Marks)\n" + ("\n".join(long_qs[:4]) or "Structure answers with definitions, key points, and examples.") + "\n\n"
            f"## Last-Minute Revision Checklist\n{checklist}\n"
        )
        return default_title, md

    # ================= 3. QUESTION GENERATOR =================
    def generate_questions(self, question_types, count, difficulty, chunks, topic=None):
        """Generate practice questions of selected types & difficulty.

        Returns (questions_list, model_used).
        Each dict: question_type, question_text, options (list or None), answer, explanation, marks.
        """
        valid_types = [t for t in question_types if t in QUESTION_TYPES]
        if not valid_types:
            valid_types = ["mcq"]
        count = max(1, min(int(count or 5), 30))
        difficulty = difficulty if difficulty in DIFFICULTIES else "medium"

        # Build balanced type plan
        plan = [valid_types[i % len(valid_types)] for i in range(count)]

        def _gemini():
            type_counts = Counter(plan)
            type_breakdown = ", ".join(f"{QUESTION_TYPES[t][0]} ({t}): {n}" for t, n in type_counts.items())
            ctx_parts = []
            for ch in chunks[:18]:
                t = ch.get("document_title") or ch.get("title") or "Document"
                ctx_parts.append(f"[Page {ch.get('page_number', 1)} | {t}] {ch['content']}")
            prompt = f"""Generate {count} high-quality practice questions from the SOURCE MATERIAL below for a college student.

Exact question types & counts required: {type_breakdown}
Difficulty level: {difficulty.upper()} ({self._difficulty_guidance(difficulty)})
{f'Topic focus: {topic}' if topic else 'Cover the most important concepts across the material.'}

Rules for each question_type:
- mcq: exactly 4 plausible, distinct options WITHOUT letter prefixes, and "answer" must be the EXACT correct option text string (also valid in "options"). Default marks = 1.
- true_false: "options" = ["True", "False"], "answer" must be either "True" or "False". Default marks = 1.
- fill_blanks: include a clear blank written as ______ inside question_text, and "answer" is the exact missing word or short phrase. Default marks = 1.
- short_answer: concise exam question answerable in 2–4 sentences; "answer" is the model short answer. Default marks = 2.
- long_answer: analytical/descriptive exam question; "answer" is a structured model answer outline (2–4 sentences or bullet points). Default marks = 5.
- important_exam: high-probability university exam question (mix short/essay phrasing suited to topic); "answer" contains key points for full marks. Default marks = 5.

Provide a brief "explanation" for every question referencing the concept or page.
Ground all questions strictly in the source material.

Return ONLY a JSON object:
{{
  "questions": [
    {{
      "question_type": "mcq|short_answer|long_answer|important_exam|true_false|fill_blanks",
      "question_text": "...",
      "options": ["...", "...", "...", "..."] or null,
      "answer": "...",
      "explanation": "...",
      "marks": 1
    }}
  ]
}}

SOURCE MATERIAL:
{chr(10).join(ctx_parts)}"""
            raw = self._call_gemini(prompt, temperature=0.4)
            data = self._parse_json_block(raw)
            items = data.get("questions") if isinstance(data, dict) else data
            if not isinstance(items, list) or not items:
                raise AIUnavailableError("AI returned no questions.")
            normalized = []
            for it in items:
                nq = self._normalize_generated_question(it, default_difficulty=difficulty)
                if nq:
                    normalized.append(nq)
            if len(normalized) < max(1, min(count, 3) // 2):
                raise AIUnavailableError(f"Only {len(normalized)} valid questions parsed out of {count}.")
            return normalized[:count]

        def _fallback():
            return self._fallback_questions(plan, difficulty, chunks, topic)

        questions, model_used = self._run_with_fallback(_gemini, _fallback)
        return questions[:count], model_used

    @staticmethod
    def _difficulty_guidance(difficulty):
        return {
            "easy": "direct recall, basic definitions, fundamental facts, straightforward identification",
            "medium": "conceptual understanding, explanation, relationships, simple application, comparison",
            "hard": "analysis, critical thinking, multi-step application, evaluation, scenarios, edge cases",
        }.get(difficulty, "conceptual understanding")

    def _normalize_generated_question(self, it, default_difficulty="medium"):
        if not isinstance(it, dict):
            return None
        qtype = str(it.get("question_type") or "short_answer").strip().lower()
        if qtype not in QUESTION_TYPES:
            return None
        qtext = " ".join(str(it.get("question_text") or "").split())
        answer = str(it.get("answer") or "").strip()
        if not qtext or not answer or len(qtext) < 8:
            return None
        explanation = str(it.get("explanation") or "").strip()[:2000] or "Answer derived from the uploaded study material."
        marks_default = QUESTION_TYPES[qtype][1]
        marks = it.get("marks", marks_default)
        try:
            marks = int(marks)
        except (TypeError, ValueError):
            marks = marks_default
        marks = max(1, min(marks, 20))

        options = None
        if qtype == "mcq":
            opts = _unique_strings([_clean_option_text(o) for o in (it.get("options") or []) if str(o).strip()])
            if len(opts) < 4:
                return None
            opts = opts[:4]
            # Match answer string to an option (or letter A-D)
            ans_clean = answer.strip()
            match_idx = None
            for i, o in enumerate(opts):
                if o.lower() == ans_clean.lower():
                    match_idx = i
                    break
            if match_idx is None:
                letter_m = re.fullmatch(r"(?i)option\s*([A-D])|([A-D])[.):]?", ans_clean)
                if letter_m:
                    li = ord((letter_m.group(1) or letter_m.group(2)).upper()) - 65
                    if 0 <= li < 4:
                        match_idx = li
            if match_idx is None:
                # fuzzy prefix match
                for i, o in enumerate(opts):
                    if ans_clean.lower() in o.lower() or o.lower() in ans_clean.lower():
                        match_idx = i
                        break
            if match_idx is None:
                return None
            answer = opts[match_idx]
            options = opts
        elif qtype == "true_false":
            low = answer.lower()
            if low.startswith("t"):
                answer = "True"
            elif low.startswith("f"):
                answer = "False"
            else:
                return None
            options = ["True", "False"]
        elif qtype == "fill_blanks":
            if "______" not in qtext and "_____" not in qtext:
                # Insert blank at key phrase if missing
                qtext = f"Fill in the blank: {qtext} Answer: ______"
            options = None

        return {
            "question_type": qtype,
            "question_text": qtext,
            "options": options,
            "answer": answer,
            "explanation": explanation,
            "marks": marks,
        }

    def _fallback_questions(self, plan, difficulty, chunks, topic):
        sentences = _extract_sentences(chunks)
        defs = _extract_definitions(sentences)
        ranked = _rank_sentences(sentences, focus_topic=topic)
        all_terms = _key_terms(sentences, limit=20)
        predicates = []
        for term, d, p in defs:
            short_d = d.rstrip(".")
            if len(short_d.split()) >= 4 and short_d.lower() not in [x.lower() for x in predicates]:
                predicates.append(short_d)
        for s, _, _ in sentences:
            words = s.split()
            if 8 <= len(words) <= 26:
                tail = " ".join(words[4:]).rstrip(".")
                if tail.lower() not in [x.lower() for x in predicates] and len(predicates) < 40:
                    predicates.append(tail)

        rng = random.Random(42 + len(sentences))
        output = []
        def_idx = 0
        sent_idx = 0

        for qtype in plan:
            difficulty_label = difficulty.capitalize()
            if qtype == "mcq":
                made = None
                if defs and def_idx < len(defs):
                    term, d, page = defs[def_idx % len(defs)]
                    def_idx += 1
                    correct = d.rstrip(".")
                    distractors = [p for p in predicates if p.lower() != correct.lower() and abs(len(p) - len(correct)) < 80]
                    distractors = distractors[:8]
                    rng.shuffle(distractors)
                    opts = _unique_strings([correct] + [d[:110] for d in distractors[:3]])
                    # Ensure 4 unique options
                    extras = [
                        "An unrelated administrative procedure not described in this concept",
                        "A historical background detail outside the scope of this definition",
                        "A generic introductory preamble without specific meaning",
                    ]
                    for e in extras:
                        if len(opts) < 4 and e.lower() not in [o.lower() for o in opts]:
                            opts.append(e)
                    rng.shuffle(opts)
                    if difficulty == "easy":
                        qtext = f"What is {term}?"
                    elif difficulty == "medium":
                        qtext = f"Which statement best describes **{term}** in this topic?".replace("**", "")
                    else:
                        qtext = f"Considering its function and characteristics, which explanation of {term} is most accurate?"
                    made = {
                        "question_type": "mcq",
                        "question_text": qtext,
                        "options": opts[:4],
                        "answer": correct,
                        "explanation": f"{term} is defined on page {page} as: {correct}.",
                        "marks": 1,
                    }
                else:
                    # Fallback cloze-style MCQ from key term in sentence
                    term = all_terms[sent_idx % len(all_terms)] if all_terms else "the main concept"
                    sent_idx += 1
                    source = ranked[sent_idx % len(ranked)][1] if ranked else term
                    qtext = f"Which term best completes or relates to the key idea about {term}?"
                    made = {
                        "question_type": "mcq",
                        "question_text": f"In the context of {topic or 'the document'}, which of the following concepts is central to \"{_clip(source, 80)}\"?",
                        "options": _unique_strings([term] + all_terms[:8])[:4] if len(_unique_strings([term] + all_terms[:8])) >= 4 else [term, "Alternative concept", "Secondary factor", "Background element"][:4],
                        "answer": term,
                        "explanation": f"{term} is a recurring key concept in this material.",
                        "marks": 1,
                    }
                # Guarantee options are clean & correct option string matches
                if made["answer"] not in made["options"]:
                    made["options"][0] = made["answer"]
                    made["options"] = _unique_strings(made["options"])
                    while len(made["options"]) < 4:
                        made["options"].append(f"Additional point {len(made['options']) + 1}")
                output.append(made)

            elif qtype == "true_false":
                if not sentences:
                    continue
                score, s, p, _ = ranked[sent_idx % len(ranked)]
                sent_idx += 1
                make_true = (sent_idx % 2 == 0)
                if make_true or not defs or not all_terms:
                    qtext = s if s.endswith((".", "?", "!")) else s + "."
                    answer = "True"
                    expl = f"This statement matches the material on page {p}."
                else:
                    # Swap term in sentence with a different term to make statement false
                    other_term = all_terms[(sent_idx + 3) % len(all_terms)]
                    target_word = None
                    words_s = s.split()
                    for w in words_s[:6]:
                        wl = w.strip(",.()").lower()
                        if len(wl) >= 4 and wl not in STOPWORDS and wl != other_term.lower():
                            target_word = w
                            break
                    if target_word:
                        modified = s.replace(target_word, other_term, 1)
                        qtext = modified if modified.endswith(".") else modified + "."
                        answer = "False"
                        expl = f"False — the original statement on page {p} is: \"{s}\" (it refers to {target_word.strip('.,')}, not {other_term})."
                    else:
                        qtext = s if s.endswith(".") else s + "."
                        answer = "True"
                        expl = f"True — directly stated on page {p}."
                output.append({
                    "question_type": "true_false",
                    "question_text": qtext,
                    "options": ["True", "False"],
                    "answer": answer,
                    "explanation": expl,
                    "marks": 1,
                })

            elif qtype == "fill_blanks":
                made_q, ans, expl = None, None, None
                if defs:
                    term, d, page = defs[def_idx % len(defs)]
                    def_idx += 1
                    # Blank out a distinctive noun in the definition or term in sentence
                    m = re.search(r"^(.*?\bis\s+(?:an?\s+|the\s+)?)(.{3,50}?)([\.,;].*)$", f"{term} is {d}", re.I)
                    if m:
                        blank_word = m.group(2).strip()
                        # Choose a meaningful single word/short phrase from blank region
                        cand_words = [w for w in blank_word.split() if len(w) >= 4 and w.lower() not in STOPWORDS]
                        chosen = cand_words[0] if cand_words else term
                        text_base = f"{term} is {d}"
                        qtext = re.sub(re.escape(chosen), "______", text_base, count=1, flags=re.I)
                        if qtext != text_base:
                            made_q, ans, expl = qtext, chosen, f"Complete statement: \"{text_base}.\" [Page {page}]"
                if not made_q and ranked:
                    _, s, p, _ = ranked[sent_idx % len(ranked)]
                    sent_idx += 1
                    words = [w for w in s.split() if len(w.strip(",.()")) >= 5 and w.lower().strip(".,()") not in STOPWORDS]
                    if words:
                        chosen = words[len(words) // 2].strip(",.()")
                        made_q = re.sub(re.escape(chosen), "______", s, count=1, flags=re.I)
                        ans, expl = chosen, f"The complete sentence on page {p} reads: \"{s}\""
                if made_q and ans:
                    if "______" not in made_q:
                        made_q = made_q.rstrip(".") + ": ______"
                    output.append({
                        "question_type": "fill_blanks",
                        "question_text": made_q,
                        "options": None,
                        "answer": ans,
                        "explanation": expl,
                        "marks": 1,
                    })

            else:
                # short_answer, long_answer, important_exam
                score, s, p, _ = ranked[sent_idx % max(1, len(ranked))]
                sent_idx += 1
                if defs:
                    term, definition, dpage = defs[(sent_idx - 1) % len(defs)]
                    related = [r[1] for r in ranked if term.lower() in r[1].lower() and r[1] != s][:2]
                else:
                    term = _clip(_first_phrase(s), 45)
                    definition = s
                    dpage = p
                    related = [r[1] for r in ranked if r[1] != s][:2]

                if qtype == "short_answer":
                    if difficulty == "easy":
                        qtext = f"Define {term} briefly."
                    elif difficulty == "medium":
                        qtext = f"Explain {term} and mention its main characteristics."
                    else:
                        qtext = f"Explain how {term} functions and why it is significant in this context."
                    answer = definition.rstrip(".") + "."
                    expl = f"Key points for {term} are discussed on page {dpage}."
                    marks = 2
                elif qtype == "long_answer":
                    if difficulty == "easy":
                        qtext = f"Describe {term} in detail with examples from your study material."
                    elif difficulty == "medium":
                        qtext = f"Explain {term} comprehensively. Discuss its key components and relationships with related concepts."
                    else:
                        qtext = f"Critically analyze {term}: evaluate its underlying principles, applications, and limitations based on the study material."
                    model_pts = [definition.rstrip(".")] + [x.rstrip(".") for x in related[:3]]
                    answer = " ".join(pt + "." for pt in model_pts if not pt.endswith("."))
                    expl = f"A complete answer covers the definition and supporting points found on pages {dpage} onwards."
                    marks = 5
                else:  # important_exam
                    qtext = f"[Important Exam Question] Discuss {term} with suitable explanations. Highlight its significance and key points that should be included in an exam answer."
                    model_pts = [definition.rstrip(".")] + [x.rstrip(".") for x in related[:3]]
                    answer = " • ".join(pt + "." for pt in model_pts if not pt.endswith("."))
                    expl = f"High-priority exam topic derived from core concepts on page {dpage}."
                    marks = 5

                output.append({
                    "question_type": qtype,
                    "question_text": qtext,
                    "options": None,
                    "answer": answer,
                    "explanation": expl,
                    "marks": marks,
                })

        # Ensure exact requested length if possible
        if len(output) < len(plan) and ranked:
            while len(output) < len(plan):
                _, s, p, _ = ranked[len(output) % len(ranked)]
                output.append({
                    "question_type": plan[len(output) % len(plan)] if plan else "short_answer",
                    "question_text": f"Explain the concept discussed in: \"{_clip(s, 90)}\"",
                    "options": None,
                    "answer": s,
                    "explanation": f"Source reference: Page {p}.",
                    "marks": 2,
                })
        return output[:len(plan)]

    # ================= 4. QUIZ GENERATOR =================
    def generate_quiz(self, count, difficulty, chunks, topic=None):
        """Generate MCQ quiz. Returns (title, questions, model_used).

        Each question: question_text, options (list of 4 strings), correct_index (0-3), explanation, marks.
        """
        count = max(1, min(int(count or 5), 30))
        difficulty = difficulty if difficulty in DIFFICULTIES else "medium"

        def _gemini():
            ctx_parts = []
            for ch in chunks[:18]:
                t = ch.get("document_title") or ch.get("title") or "Document"
                ctx_parts.append(f"[Page {ch.get('page_number', 1)} | {t}] {ch['content']}")
            prompt = f"""Create a {difficulty.upper()} level multiple-choice quiz with exactly {count} questions based ONLY on the source material below.
{f'Topic focus: {topic}' if topic else ''}

Difficulty expectations: {self._difficulty_guidance(difficulty)}.

Requirements for EVERY question:
- "question_text": clear, unambiguous standalone MCQ question.
- "options": EXACTLY 4 distinct, plausible answer strings WITHOUT A/B/C/D prefixes.
- "correct_index": integer 0, 1, 2, or 3 indicating which item in "options" is correct. Vary the position of correct answers.
- "explanation": 1–2 sentence explanation of why that answer is correct (reference the page if helpful).
- "marks": 1

Return ONLY valid JSON:
{{
  "title": "Short engaging quiz title",
  "questions": [
    {{
      "question_text": "...",
      "options": ["opt1", "opt2", "opt3", "opt4"],
      "correct_index": 0,
      "explanation": "...",
      "marks": 1
    }}
  ]
}}

SOURCE MATERIAL:
{chr(10).join(ctx_parts)}"""
            raw = self._call_gemini(prompt, temperature=0.45)
            data = self._parse_json_block(raw)
            if not isinstance(data, dict):
                raise AIUnavailableError("Expected JSON object for quiz.")
            items = data.get("questions") or []
            title = str(data.get("title") or topic or "AI Practice Quiz").strip()[:200]
            normalized = []
            for it in items:
                nq = self._normalize_quiz_mcq(it)
                if nq:
                    normalized.append(nq)
            if len(normalized) < max(1, min(count, 3) // 2):
                raise AIUnavailableError(f"Only {len(normalized)} valid MCQs returned.")
            return title, normalized[:count]

        def _fallback():
            qs = self._fallback_quiz_mcqs(count, difficulty, chunks, topic)
            return (f"{topic.strip()} Quiz" if topic and topic.strip() else f"{difficulty.title()} Practice Quiz"), qs

        (title, questions), model_used = self._run_with_fallback(_gemini, _fallback)
        return title, questions[:count], model_used

    def _normalize_quiz_mcq(self, it):
        if not isinstance(it, dict):
            return None
        qtext = " ".join(str(it.get("question_text") or "").split())
        if len(qtext) < 8:
            return None
        opts = _unique_strings([_clean_option_text(o) for o in (it.get("options") or []) if str(o).strip()])
        if len(opts) < 4:
            return None
        opts = opts[:4]

        ci = it.get("correct_index")
        if ci is None:
            ca = str(it.get("correct_answer") or it.get("answer") or "").strip()
            for i, o in enumerate(opts):
                if o.lower() == ca.lower():
                    ci = i
                    break
            if ci is None and re.fullmatch(r"(?i)[A-D]", ca):
                ci = ord(ca.upper()) - 65
        try:
            ci = int(ci)
        except (TypeError, ValueError):
            return None
        if ci < 0 or ci > 3:
            return None

        # Shuffle to avoid positional bias and recompute correct_index
        order = list(range(4))
        random.shuffle(order)
        new_opts = [opts[i] for i in order]
        new_ci = order.index(ci)

        explanation = str(it.get("explanation") or "").strip()[:2000] or f"The correct answer is \"{new_opts[new_ci]}\" based on the study material."
        return {
            "question_text": qtext,
            "options": new_opts,
            "correct_index": new_ci,
            "explanation": explanation,
            "marks": 1,
        }

    def _fallback_quiz_mcqs(self, count, difficulty, chunks, topic):
        sentences = _extract_sentences(chunks)
        defs = _extract_definitions(sentences)
        ranked = _rank_sentences(sentences, focus_topic=topic)
        predicates = [d.rstrip(".") for _, d, _ in defs]
        terms = [t for t, _, _ in defs]
        extra_terms = _key_terms(sentences, limit=30)
        all_term_pool = _unique_strings(terms + extra_terms)

        qs = []
        # First use definition-based MCQs
        for idx, (term, d, page) in enumerate(defs):
            if len(qs) >= count:
                break
            correct = d.rstrip(".")
            distractors = [p for p in predicates if p.lower() != correct.lower()]
            random.Random(idx + 7).shuffle(distractors)
            opts = [correct] + [x for x in distractors[:3] if x != correct]
            filler = ["A regulatory process unrelated to this topic", "A historical event outside this subject area", "A formatting convention with no conceptual meaning", "A measurement unit from an unrelated field"]
            fi = 0
            while len(_unique_strings(opts)) < 4 and fi < len(filler):
                opts.append(filler[fi])
                fi += 1
            opts = _unique_strings(opts)[:4]
            random.Random(idx * 31 + 5).shuffle(opts)
            ci = opts.index(correct)
            if difficulty == "easy":
                qtext = f"What is the best definition of {term}?"
            elif difficulty == "medium":
                qtext = f"Which of the following best explains {term} as presented in your study material?"
            else:
                qtext = f"Based on the underlying concepts of {term}, which interpretation is most accurate?"
            qs.append({
                "question_text": qtext,
                "options": opts,
                "correct_index": ci,
                "explanation": f"{term} is described on page {page} as: {correct}.",
                "marks": 1,
            })

        # Supplement with cloze MCQs (choose correct term from sentence, distractors from other terms)
        i = 0
        while len(qs) < count and ranked and len(all_term_pool) >= 2:
            _, s, p, _ = ranked[i % len(ranked)]
            i += 1
            # pick a term in sentence or fallback key term
            present = [t for t in all_term_pool if re.search(r"\b" + re.escape(t) + r"\b", s, re.I)]
            if not present:
                continue
            correct = present[0]
            pattern = re.compile(r"\b" + re.escape(correct) + r"\b", re.I)
            qtext = pattern.sub("______", s, count=1)
            if "______" not in qtext:
                continue
            pool = [t for t in all_term_pool if t.lower() != correct.lower()]
            random.Random(i * 13).shuffle(pool)
            opts = [correct] + pool[:3]
            while len(opts) < 4:
                opts.append(f"Distractor concept {len(opts)}")
            random.Random(i * 17 + 3).shuffle(opts)
            ci = opts.index(correct)
            qs.append({
                "question_text": f"Complete the statement: {qtext}",
                "options": opts[:4],
                "correct_index": ci,
                "explanation": f"On page {p}, the complete statement reads: \"{s}\"",
                "marks": 1,
            })

        # Absolute last-resort (only for extremely tiny synthetic PDFs with < 1 definable sentence)
        base_text = " ".join(c["content"] for c in chunks)[:600]
        words_pool = _unique_strings(tokenize(base_text))
        while len(qs) < count:
            k = len(qs)
            correct = words_pool[k % len(words_pool)] if words_pool else f"concept {k + 1}"
            distractors = [w for w in words_pool if w.lower() != correct.lower()][:3]
            while len(distractors) < 3:
                distractors.append(f"alternative option {len(distractors) + 1}")
            opts = [correct] + distractors
            random.Random(k * 19 + 1).shuffle(opts)
            ci = opts.index(correct)
            qs.append({
                "question_text": f"Which key term from your document best relates to this concept ({_clip(base_text, 70)})?",
                "options": opts,
                "correct_index": ci,
                "explanation": f"'{correct}' appears directly in your uploaded study material.",
                "marks": 1,
            })
        return qs[:count]


def _first_phrase(sentence):
    parts = re.split(r"[,;:]|—| – ", sentence, maxsplit=1)
    return parts[0].strip() if parts and parts[0].strip() else sentence


def get_ai_service():
    return AIService(current_app)
