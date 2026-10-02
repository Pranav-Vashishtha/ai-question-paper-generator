"""Syllabus text extraction and section pruning (Stage 1)."""
from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

logger = logging.getLogger(__name__)


class SyllabusExtractionError(Exception):
    """Base exception for syllabus extraction errors."""


class PasswordProtectedPDFError(SyllabusExtractionError):
    """Raised when uploaded PDF is encrypted."""


class ScannedPDFError(SyllabusExtractionError):
    """Raised when PDF has little or no extractable text."""


class CorruptPDFError(SyllabusExtractionError):
    """Raised when PDF file is corrupt or unreadable."""


NON_SYLLABUS_HEADING_REGEX = re.compile(
    r"^(?:\d+[\.\)]|[ivxlcdm]+[\.\)])?\s*(?:"
    r"suggested\s+practicals?(?:\s+list|\s+work)?|"
    r"practicals?(?:\s+list|\s+examination|\s+work)?|"
    r"laboratory\s+(?:work|experiments?)|"
    r"lab\s+(?:experiments?|work|test)|"
    r"experiments?(?:\s+and\s+activities)?|"
    r"suggested\s+projects?(?:\s+work|\s+suggestions?)?|"
    r"project(?:\s+work)?|"
    r"investigatory\s+projects?|"
    r"question\s+paper\s+design|"
    r"design\s+of\s+question\s+paper|"
    r"typology\s+of\s+questions|"
    r"learning\s+outcomes?|"
    r"learning\s+objectives?|"
    r"course\s+objectives?|"
    r"course\s+outcomes?|"
    r"rationale|"
    r"general\s+instructions|"
    r"course\s+structure|"
    r"unit\s*[/]?\s*chapters?\s*[/]?\s*marks|"
    r"distribution\s+of\s+(?:theory\s+)?marks|"
    r"scheme\s+of\s+(?:examination|assessment|marks)|"
    r"evaluation\s+scheme|"
    r"prescribed\s+books?|"
    r"reference\s+books?|"
    r"text\s*books?|"
    r"suggested\s+reading(?:\s+material)?|"
    r"(?:guidelines\s+for\s+)?visually\s+impaired(?:\s+students?)?"
    r")\b",
    re.I,
)

CONTENT_RESUME_HEADING_REGEX = re.compile(
    r"^(?:#+\s*)?(?:"
    r"class\s+(?:xi\s*i|xii|xi)\b|"
    r"(?:unit|module|chapter|part)\s*[\s:.\-–—]+(?:[ivxlcdm]+|\d+|[A-D])\b"
    r")",
    re.I,
)


def _rejoin_hyphenated_words(text: str) -> str:
    """Rejoin hyphenated words split across line breaks: 'mea-\\nsurement' -> 'measurement'."""
    return re.sub(r"(\b\w+)-\s*\n\s*(\w+\b)", r"\1\2", text)


def _clean_page_lines(raw_page_text: str) -> list[str]:
    """Normalize unicode, bullets, and whitespace for lines in a single page."""
    normalized = unicodedata.normalize("NFKC", raw_page_text)
    # Replace common private-use/bullet characters with standard bullet
    normalized = re.sub(r"[\uf0b7\uf0a7\u25cf\u2022]", "•", normalized)
    # Rejoin line-end hyphenated words
    normalized = _rejoin_hyphenated_words(normalized)

    lines: list[str] = []
    for line in normalized.splitlines():
        # Collapse excessive horizontal spaces while keeping line
        s = re.sub(r"[ \t]+", " ", line).strip()
        if not s:
            continue
        # Drop standalone page numbers (e.g. '3', 'Page 12 of 30')
        if re.match(r"^\d{1,3}$", s) or re.match(r"^page\s+\d+(\s+of\s+\d+)?$", s, re.I):
            continue
        lines.append(s)
    return lines


def prune_non_syllabus_sections(text: str) -> str:
    """
    Split text into sections and drop non-syllabus portions (practicals, books, exam design, etc.)
    Resumes keeping lines when a valid syllabus unit or class heading is reached.
    """
    lines = text.splitlines()
    output: list[str] = []
    pruning = False

    for line in lines:
        s = line.strip()
        if not s:
            continue

        if CONTENT_RESUME_HEADING_REGEX.match(s):
            pruning = False
        elif NON_SYLLABUS_HEADING_REGEX.match(s):
            pruning = True

        if not pruning:
            output.append(s)

    return "\n".join(output)


def extract_and_clean_syllabus(path: Path | str) -> str:
    """
    Extract text from a PDF, DOCX, or TXT file, apply normalizations, deduplicate
    repeated headers/footers, and prune non-syllabus sections.
    """
    file_path = Path(path)
    suffix = file_path.suffix.lower()

    if suffix == ".pdf":
        return _extract_from_pdf(file_path)
    elif suffix == ".docx":
        return _extract_from_docx(file_path)
    elif suffix == ".txt":
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        cleaned = "\n".join(_clean_page_lines(raw))
        return prune_non_syllabus_sections(cleaned)
    else:
        raw = file_path.read_bytes().decode("utf-8", errors="ignore")
        cleaned = "\n".join(_clean_page_lines(raw))
        return prune_non_syllabus_sections(cleaned)


def _extract_from_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
        from pypdf.errors import FileNotDecryptedError, PdfReadError
    except ImportError as exc:
        raise CorruptPDFError("pypdf library is required for PDF parsing.") from exc

    try:
        reader = PdfReader(str(path))
    except (PdfReadError, Exception) as exc:
        raise CorruptPDFError("This PDF file appears to be corrupted or invalid.") from exc

    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            raise PasswordProtectedPDFError("This PDF is password-protected. Please upload an unprotected PDF.")
        if reader.is_encrypted:
            raise PasswordProtectedPDFError("This PDF is password-protected. Please upload an unprotected PDF.")

    num_pages = len(reader.pages)
    pages_lines: list[list[str]] = []
    total_raw_chars = 0

    for page in reader.pages:
        raw_text = ""
        try:
            raw_text = page.extract_text(extraction_mode="layout") or ""
        except Exception:
            try:
                raw_text = page.extract_text() or ""
            except Exception:
                raw_text = ""

        total_raw_chars += len(raw_text.strip())
        lines = _clean_page_lines(raw_text)
        pages_lines.append(lines)

    # Check for scanned or image-only PDF
    if total_raw_chars < 100 or (num_pages > 1 and (total_raw_chars / num_pages) < 15):
        raise ScannedPDFError("This PDF looks scanned or image-only. Upload a text-based PDF or run OCR first.")

    # Deduplicate repeated running headers / footers across pages
    line_counts: dict[str, int] = {}
    for lines in pages_lines:
        seen_in_page = set()
        for line in lines:
            if len(line) > 5 and line not in seen_in_page:
                seen_in_page.add(line)
                line_counts[line] = line_counts.get(line, 0) + 1

    repeated_headers_footers = {
        l
        for l, count in line_counts.items()
        if count >= 3
        and not re.search(r"^(?:class\s+(?:xi|xii)|unit[\s:.\-–—]|module[\s:.\-–—]|chapter[\s:.\-–—])", l, re.I)
    }

    all_cleaned_lines: list[str] = []
    for lines in pages_lines:
        for line in lines:
            if line not in repeated_headers_footers:
                all_cleaned_lines.append(line)

    combined_text = "\n".join(all_cleaned_lines)
    return prune_non_syllabus_sections(combined_text)


def _extract_from_docx(path: Path) -> str:
    try:
        from docx import Document
        doc = Document(str(path))
        raw_lines = [p.text for p in doc.paragraphs if p.text.strip()]
        cleaned = "\n".join(_clean_page_lines("\n".join(raw_lines)))
        return prune_non_syllabus_sections(cleaned)
    except Exception as exc:
        logger.warning("python-docx extraction failed: %s", exc)
        raw = path.read_bytes().decode("utf-8", errors="ignore")
        cleaned = "\n".join(_clean_page_lines(raw))
        return prune_non_syllabus_sections(cleaned)
